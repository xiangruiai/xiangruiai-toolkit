import AppKit
import Foundation
import Vision

func emit(_ value: Any) {
    guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]),
          let output = String(data: data, encoding: .utf8) else { exit(2) }
    print(output)
}

guard CommandLine.arguments.count == 3 else {
    emit(["error": "usage: classify|marks image"])
    exit(2)
}
let mode = CommandLine.arguments[1]
let path = CommandLine.arguments[2]
guard let image = NSImage(contentsOfFile: path),
      let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    emit(["error": "cannot read image"])
    exit(2)
}

func region(_ rect: CGRect, kind: String) -> [String: Any] {
    let x = max(Int(floor(rect.minX * CGFloat(cg.width))), 0)
    let y = max(Int(floor((1 - rect.maxY) * CGFloat(cg.height))), 0)
    let right = min(Int(ceil(rect.maxX * CGFloat(cg.width))), cg.width)
    let bottom = min(Int(ceil((1 - rect.minY) * CGFloat(cg.height))), cg.height)
    return ["kind": kind, "box": [x, y, right - x, bottom - y]]
}

let handler = VNImageRequestHandler(cgImage: cg, options: [:])
do {
    if mode == "classify" {
        let request = VNClassifyImageRequest()
        try handler.perform([request])
        let rows = (request.results ?? []).filter { $0.confidence >= 0.02 }.map {
            ["identifier": $0.identifier, "confidence": Double($0.confidence)] as [String: Any]
        }
        emit(["available": true, "labels": rows])
    } else if mode == "marks" {
        // Return regions only. Never store recognized strings or barcode payloads.
        let text = VNRecognizeTextRequest()
        text.recognitionLevel = .accurate
        text.usesLanguageCorrection = false
        if #available(macOS 13.0, *) {
            text.automaticallyDetectsLanguage = true
        }
        let codes = VNDetectBarcodesRequest()
        try handler.perform([text, codes])
        let words = (text.results ?? []).map { region($0.boundingBox, kind: "text") }
        let bars = (codes.results ?? []).map { region($0.boundingBox, kind: "barcode") }
        emit(["available": true, "regions": words + bars])
    } else {
        emit(["error": "unknown mode"])
        exit(2)
    }
} catch {
    emit(["available": false])
    exit(3)
}
