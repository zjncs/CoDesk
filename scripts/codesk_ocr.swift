import Foundation
import Vision
import AppKit

guard CommandLine.arguments.count >= 2 else {
    fputs("Usage: codesk-ocr <image_path>\n", stderr)
    exit(1)
}

let imagePath = CommandLine.arguments[1]
let imageURL = URL(fileURLWithPath: imagePath)

guard let nsImage = NSImage(contentsOf: imageURL),
      var rect = Optional(NSRect(origin: .zero, size: nsImage.size)),
      let cgImage = nsImage.cgImage(forProposedRect: &rect, context: nil, hints: nil) else {
    print("{\"text\":\"\",\"blocks\":[]}")
    exit(0)
}

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true
request.recognitionLanguages = ["zh-Hans", "en-US"]

let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
do {
    try handler.perform([request])
    let observations = request.results ?? []
    var rawBlocks: [(topY: Double, minX: Double, text: String, conf: Double, bbox: [Double])] = []
    for obs in observations {
        if let candidate = obs.topCandidates(1).first {
            let txt = candidate.string.trimmingCharacters(in: .whitespacesAndNewlines)
            let conf = Double(candidate.confidence)
            let topY = 1.0 - Double(obs.boundingBox.maxY)
            let minX = Double(obs.boundingBox.minX)
            let width = Double(obs.boundingBox.width)
            let height = Double(obs.boundingBox.height)
            // Skip macOS top menu bar, bottom Dock, and low-confidence icon gibberish
            if txt.isEmpty || conf < 0.50 { continue }
            if topY < 0.035 && height < 0.04 { continue }
            if topY > 0.945 && height < 0.05 { continue }
            rawBlocks.append((topY, minX, txt, conf, [minX, topY, width, height]))
        }
    }
    // Sort in natural top-to-bottom, left-to-right reading order
    rawBlocks.sort { a, b in
        if abs(a.topY - b.topY) > 0.015 {
            return a.topY < b.topY
        }
        return a.minX < b.minX
    }
    var lines: [String] = []
    var blocks: [[String: Any]] = []
    for item in rawBlocks {
        lines.append(item.text)
        blocks.append([
            "text": item.text,
            "confidence": item.conf,
            "bbox": item.bbox
        ])
    }
    let payload: [String: Any] = [
        "text": lines.joined(separator: "\n"),
        "blocks": blocks
    ]
    let data = try JSONSerialization.data(withJSONObject: payload, options: [])
    if let jsonStr = String(data: data, encoding: .utf8) {
        print(jsonStr)
    }
} catch {
    print("{\"text\":\"\",\"blocks\":[]}")
}
