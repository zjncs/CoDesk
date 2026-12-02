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
    var lines: [String] = []
    var blocks: [[String: Any]] = []
    for obs in observations {
        if let candidate = obs.topCandidates(1).first {
            let txt = candidate.string.trimmingCharacters(in: .whitespacesAndNewlines)
            if !txt.isEmpty {
                lines.append(txt)
                blocks.append([
                    "text": txt,
                    "confidence": Double(candidate.confidence)
                ])
            }
        }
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
