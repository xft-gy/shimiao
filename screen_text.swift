// Read length-prefixed images from a local pipe. No files or network access.
import Foundation
import Vision
import ImageIO

let input = FileHandle.standardInput
func read(_ length: Int) -> Data? {
    var bytes = Data()
    while bytes.count < length {
        let chunk = input.readData(ofLength: length - bytes.count)
        if chunk.isEmpty { return nil }
        bytes.append(chunk)
    }
    return bytes
}

func recognize(_ data: Data) throws -> [[String: Any]] {
    guard let image = CGImageSourceCreateWithData(data as CFData, nil),
          let frame = CGImageSourceCreateImageAtIndex(image, 0, nil) else { return [] }
    let ocr = VNRecognizeTextRequest()
    ocr.recognitionLevel = .accurate
    ocr.recognitionLanguages = ["zh-Hans", "en-US"]
    ocr.usesLanguageCorrection = true
    ocr.minimumTextHeight = 0.012
    try VNImageRequestHandler(cgImage: frame, options: [:]).perform([ocr])
    return (ocr.results ?? []).compactMap { obs in
        guard let text = obs.topCandidates(1).first, text.confidence >= 0.45 else { return nil }
        return ["text": text.string, "h": obs.boundingBox.height, "y": obs.boundingBox.midY] as [String: Any]
    }
}

while let header = read(4) {
    let length = header.reduce(0) { $0 * 256 + Int($1) }
    guard length > 0, length <= 8000000, let data = read(length) else { break }
    try autoreleasepool {
        let result = try recognize(data)
        var output = try JSONSerialization.data(withJSONObject: result)
        output.append(10)
        FileHandle.standardOutput.write(output)
    }
}
