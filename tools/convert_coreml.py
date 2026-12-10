#!/usr/bin/env python3
"""把服务器的 PyTorch 模型转成 iOS 能跑的 CoreML 格式 (.mlpackage)。

两个自定义 ResNet18 分类器（牌名 / 槽位）在这里转。
归一化 (x-0.5)/0.5 放在 Swift 端做，CoreML 输入是原始 RGB float，
避免 coremltools 各版本 ImageType scale/bias 行为的差异。

4 个 YOLO 检测模型在 Codemagic 的 Mac 上用 ultralytics 自带导出
（见 codemagic.yaml 的 convert-yolo 步骤）。

用法:
    python tools/convert_coreml.py --models-dir /path/to/models --out-dir /path/to/CoreMLModels
"""
import argparse
import os

import coremltools as ct
import torch
from torch import nn
from torchvision import models


def build_resnet18(num_classes: int) -> nn.Module:
    m = models.resnet18(weights=None)
    m.fc = nn.Linear(m.fc.in_features, num_classes)
    m.eval()
    return m


def _convert(model: nn.Module, size: int, out: str, desc: str):
    example = torch.rand(1, 3, size, size)
    traced = torch.jit.trace(model, example)
    mlmodel = ct.convert(
        traced,
        inputs=[ct.TensorType(name='image', shape=example.shape)],
        outputs=[ct.TensorType(name='logits')],
        minimum_deployment_target=ct.target.iOS16,
    )
    mlmodel.author = 'mahjong-reader'
    mlmodel.short_description = desc
    mlmodel.save(out)
    print(f'[OK] -> {out}')


def convert_unified(models_dir: str, out_dir: str):
    ck = torch.load(os.path.join(models_dir, 'unified_cls27.pt'),
                    map_location='cpu', weights_only=False)
    classes = ck['classes']
    m = build_resnet18(len(classes))
    m.load_state_dict(ck['state'])
    m.eval()
    _convert(m, 96, os.path.join(out_dir, 'UnifiedCls27.mlpackage'),
             '27 种麻将牌名分类; 输入 RGB float [0,1], 需 (x-0.5)/0.5')
    # 类名写成 sidecar，Swift 侧读取
    with open(os.path.join(out_dir, 'UnifiedCls27.classes.txt'), 'w') as f:
        f.write('\n'.join(classes))
    print(f'      classes({len(classes)}) 已写出')


def convert_slot(models_dir: str, out_dir: str):
    ck = torch.load(os.path.join(models_dir, 'river_slot_cls.pt'),
                    map_location='cpu', weights_only=False)
    m = build_resnet18(2)
    m.load_state_dict(ck['state'])
    m.eval()
    _convert(m, 48, os.path.join(out_dir, 'RiverSlotCls.mlpackage'),
             '牌河槽位有牌/空 (0=空 1=有牌); 输入 RGB float [0,1], 需 (x-0.5)/0.5')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--models-dir', required=True)
    ap.add_argument('--out-dir', required=True)
    args = ap.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)
    convert_unified(args.models_dir, args.out_dir)
    convert_slot(args.models_dir, args.out_dir)
    print('全部转换完成')
