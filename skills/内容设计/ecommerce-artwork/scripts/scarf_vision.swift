import AppKit
import Foundation
import Vision

func emit(_ value: Any) {
    let data = try! JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
    print(String(data: data, encoding: .utf8)!)
}

guard CommandLine.arguments.count == 3 else {
    emit(["error": "usage: classify|ocr image"])
    exit(2)
}
let mode = CommandLine.arguments[1]
let path = CommandLine.arguments[2]
guard let image = NSImage(contentsOfFile: path),
      let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    emit(["error": "cannot read image"])
    exit(2)
}
let handler = VNImageRequestHandler(cgImage: cg, options: [:])
if mode == "classify" {
    let request = VNClassifyImageRequest()
    try handler.perform([request])
    let rows = (request.results ?? []).filter { $0.confidence >= 0.02 }.map {
        ["identifier": $0.identifier, "confidence": Double($0.confidence)] as [String: Any]
    }
    emit(["labels": rows])
} else if mode == "ocr" {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.recognitionLanguages = ["en-US", "zh-Hans"]
    request.minimumTextHeight = 0.001
    try handler.perform([request])
    let rows = (request.results ?? []).map { item -> [String: Any] in
        let box = item.boundingBox
        return [
            "text": item.topCandidates(1).first?.string ?? "",
            "confidence": Double(item.topCandidates(1).first?.confidence ?? 0),
            "x": Double(box.origin.x), "y": Double(box.origin.y),
            "width": Double(box.size.width), "height": Double(box.size.height)
        ]
    }
    emit(["lines": rows])
} else {
    emit(["error": "unknown mode"])
    exit(2)
}
