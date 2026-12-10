import Foundation
import CoreML
import UIKit
import Vision

/// 本地麻将识别器：用 CoreML 模型对切出的牌块做 27 类牌名分类。
/// 图像预处理与服务器保持一致：RGB float，归一化 (x-0.5)/0.5。
final class MahjongRecognizer {

    /// 27 类顺序，与 UnifiedCls27.classes.txt / 训练时一致。
    static let classes = [
        "1万", "1条", "1筒", "2万", "2条", "2筒",
        "3万", "3条", "3筒", "4万", "4条", "4筒",
        "5万", "5条", "5筒", "6万", "6条", "6筒",
        "7万", "7条", "7筒", "8万", "8条", "8筒",
        "9万", "9条", "9筒",
    ]

    private let cls: UnifiedCls27

    init() throws {
        let config = MLModelConfiguration()
        config.computeUnits = .all
        self.cls = try UnifiedCls27(configuration: config)
    }

    /// 对单张牌块分类，返回 (牌名, 置信度)。
    func classify tile(_ image: UIImage) -> (String, Float)? {
        guard let rgb = image.to96RGBFloat() else { return nil }
        guard let arr = try? MLMultiArray(shape: [1, 3, 96, 96], dataType: .float32) else { return nil }
        let p = arr.dataPointer.assumingMemoryBound(to: Float.self)
        // rgb 布局 [R平面][G平面][B平面]；CoreML 输入 NCHW
        for c in 0..<3 {
            for y in 0..<96 {
                for x in 0..<96 {
                    let v = rgb[(c * 96 + y) * 96 + x]
                    p[c * 96 * 96 + y * 96 + x] = (v - 0.5) / 0.5
                }
            }
        }
        guard let out = try? cls.prediction(image: arr).logits else { return nil }
        let vals = [Float](UnsafeBufferPointer(start: out.dataPointer.assumingMemoryBound(to: Float.self),
                                               count: out.count))
        var best = 0; var bv = -Float.infinity
        for (i, v) in vals.enumerated() where v > bv { best = i; bv = v }
        // softmax 置信度
        let mx = vals.max() ?? 0
        let exps = vals.map { exp($0 - mx) }
        let sum = exps.reduce(0, +)
        let conf = sum > 0 ? exps[best] / sum : 0
        return (Self.classes[best], conf)
    }

    /// 从整屏截图切出手牌区并逐张识别。
    /// 手牌位于画面底部中间，等间距排列（标准布局 13 张）。
    func recognizeHand(from image: UIImage) -> [(String, Float)] {
        guard let cg = image.cgImage else { return [] }
        let w = cg.width, h = cg.height
        // 手牌区：底部 ~22% 高度，横向中间 ~70%
        let handTop = Int(Double(h) * 0.74)
        let handBot = Int(Double(h) * 0.97)
        let left = Int(Double(w) * 0.16)
        let right = Int(Double(w) * 0.84)
        guard let region = cg.cropping(to: CGRect(x: left, y: handTop,
                                                   width: right - left, height: handBot - handTop))
        else { return [] }

        let n = 13
        let tileW = (right - left) / n
        var result: [(String, Float)] = []
        for i in 0..<n {
            let r = CGRect(x: i * tileW, y: 0, width: tileW, height: handBot - handTop)
            guard let tileCG = region.cropping(to: r) else { continue }
            let tileImg = UIImage(cgImage: tileCG)
            if let res = classify(tileImg) { result.append(res) }
        }
        return result
    }
}

extension UIImage {
    /// 缩放成 96x96，输出 RGB 交错分离平面 [R][G][B]，取值 0~1。
    func to96RGBFloat() -> [Float]? {
        guard let cg = cgImage else { return nil }
        let s = 96
        let cs = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(data: nil, width: s, height: s, bitsPerComponent: 8,
                                  bytesPerRow: s * 4, space: cs,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        else { return nil }
        ctx.interpolationQuality = .high
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: s, height: s))
        guard let data = ctx.data else { return nil }
        let ptr = data.assumingMemoryBound(to: UInt8.self)
        var out = [Float](repeating: 0, count: s * s * 3)
        for i in 0..<(s * s) {
            let r = Float(ptr[i * 4]) / 255
            let g = Float(ptr[i * 4 + 1]) / 255
            let b = Float(ptr[i * 4 + 2]) / 255
            out[i] = r
            out[s * s + i] = g
            out[2 * s * s + i] = b
        }
        return out
    }
}
