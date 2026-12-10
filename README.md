# 麻将读牌 · 本地识别 App

iPhone 本地识别麻将截图并给出出牌建议，图不出手机、不依赖服务器。

## 构建

推送到 `main` 会自动触发 `.github/workflows/build.yml`，在 GitHub 托管的 Mac 上编译，产出 `MahjongReader-unsigned.ipa`（在 Actions 运行页的 Artifacts 下载）。

也可以到 Actions 页手动点 "Run workflow"。

## 结构

- `project.yml` — XcodeGen 工程描述（在 Linux 上维护，云端生成 .xcodeproj）
- `Sources/` — Swift 源码
- `.github/workflows/build.yml` — 云端编译脚本

## 进度

- [x] 云端编译地基（Swift 骨架 + XcodeGen + Actions）
- [ ] CoreML 识别模型
- [ ] 嵌入式 Python 决策逻辑
- [ ] 签名安装
