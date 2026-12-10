import SwiftUI
import PhotosUI

struct ContentView: View {
    @State private var selectedItem: PhotosPickerItem?
    @State private var selectedImage: UIImage?
    @State private var result: String = "选择一张麻将截图开始识别"
    @State private var isBusy = false

    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                Text("麻将读牌")
                    .font(.largeTitle.bold())

                // 图片预览区
                ZStack {
                    if let img = selectedImage {
                        Image(uiImage: img)
                            .resizable()
                            .scaledToFit()
                            .frame(maxHeight: 380)
                            .cornerRadius(12)
                    } else {
                        RoundedRectangle(cornerRadius: 12)
                            .fill(Color(.systemGray6))
                            .frame(height: 260)
                            .overlay(
                                VStack {
                                    Image(systemName: "photo.on.rectangle.angled")
                                        .font(.system(size: 44))
                                        .foregroundColor(.gray)
                                    Text("尚未选择截图")
                                        .foregroundColor(.gray)
                                }
                            )
                    }
                }
                .padding(.horizontal)

                // 从相册选图
                PhotosPicker(selection: $selectedItem, matching: .images) {
                    Label("选择截图", systemImage: "photo")
                        .frame(maxWidth: .infinity)
                        .padding()
                        .background(Color.blue)
                        .foregroundColor(.white)
                        .cornerRadius(10)
                }
                .padding(.horizontal)
                .onChange(of: selectedItem) { _, newItem in
                    Task {
                        if let data = try? await newItem?.loadTransferable(type: Data.self),
                           let img = UIImage(data: data) {
                            selectedImage = img
                        }
                    }
                }

                // 识别按钮
                Button {
                    guard let img = selectedImage else { return }
                    isBusy = true
                    result = "识别中…"
                    Task.detached(priority: .userInitiated) {
                        let r: String
                        do {
                            let rec = (try? MahjongRecognizer()) ?? MahjongRecognizer()
                            let tiles = rec.recognizeHand(from: img)
                            if tiles.isEmpty {
                                r = "没识别到手牌，换张清晰的截图试试"
                            } else {
                                let names = tiles.map { $0.0 + ($0.1 < 0.6 ? "?" : "") }.joined(separator: " ")
                                r = "手牌：\(names)\n共 \(tiles.count) 张"
                            }
                        } catch {
                            r = "识别失败：\(error.localizedDescription)"
                        }
                        await MainActor.run {
                            self.result = r
                            self.isBusy = false
                        }
                    }
                } label: {
                    if isBusy {
                        ProgressView()
                            .frame(maxWidth: .infinity)
                            .padding()
                    } else {
                        Text("开始识别")
                            .frame(maxWidth: .infinity)
                            .padding()
                            .background(selectedImage == nil ? Color.gray : Color.green)
                            .foregroundColor(.white)
                            .cornerRadius(10)
                    }
                }
                .disabled(selectedImage == nil || isBusy)
                .padding(.horizontal)

                // 结果区
                VStack(alignment: .leading, spacing: 8) {
                    Text("出牌建议")
                        .font(.headline)
                    Text(result)
                        .font(.title2)
                        .foregroundColor(.red)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding()
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color(.systemGray6))
                .cornerRadius(12)
                .padding(.horizontal)

                Spacer()
            }
            .padding(.top)
        }
    }
}

#Preview {
    ContentView()
}
