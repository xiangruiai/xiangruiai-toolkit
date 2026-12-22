import AppKit
import Foundation
import Vision

func emit(_ value: Any) {
    let data = try! JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
    print(String(data: data, encoding: .utf8)!)
}

guard CommandLine.arguments.count == 3 else {
    emit(["error": "usage: classify image"])
    exit(2)
}
let mode = CommandLine.arguments[1]
let path = CommandLine.arguments[2]
guard mode == "classify" else {
    emit(["error": "unknown mode"])
    exit(2)
}
guard let image = NSImage(contentsOfFile: path),
      let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    emit(["error": "cannot read image"])
    exit(2)
}
let handler = VNImageRequestHandler(cgImage: cg, options: [:])
let request = VNClassifyImageRequest()
try handler.perform([request])
let rows = (request.results ?? []).filter { $0.confidence >= 0.02 }.map {
    ["identifier": $0.identifier, "confidence": Double($0.confidence)] as [String: Any]
}
emit(["labels": rows])
