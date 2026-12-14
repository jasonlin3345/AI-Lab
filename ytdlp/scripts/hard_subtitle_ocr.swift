import AVFoundation
import Foundation
import Vision

struct Options {
    static let usage = "Usage: swift hard_subtitle_ocr.swift VIDEO [--probe [--probe-at SECONDS]...] [--fps 2] [--languages zh-Hans,zh-Hant,en-US]"

    let input: URL
    var fps = 2.0
    var languages = ["zh-Hans", "zh-Hant", "en-US"]
    var mode = ScanMode.full
    var probeCenters = [Double]()

    init(_ arguments: [String]) throws {
        var iterator = arguments.makeIterator()
        guard let path = iterator.next(), !path.hasPrefix("-") else {
            throw ScriptError("Supply a local video file. \(Self.usage)")
        }
        input = URL(fileURLWithPath: path)

        while let flag = iterator.next() {
            switch flag {
            case "--probe":
                mode = .probe
            case "--probe-at":
                guard let value = iterator.next(), let center = Double(value), center.isFinite, center >= 0 else {
                    throw ScriptError("--probe-at requires a nonnegative time in seconds")
                }
                probeCenters.append(center)
            case "--fps":
                guard let value = iterator.next(), let number = Double(value), number > 0, number <= 60 else {
                    throw ScriptError("--fps must be a number greater than 0 and at most 60")
                }
                fps = number
            case "--languages":
                languages = (iterator.next() ?? "").split(separator: ",")
                    .map { $0.trimmingCharacters(in: .whitespaces) }
                    .filter { !$0.isEmpty }
                guard !languages.isEmpty else {
                    throw ScriptError("--languages requires comma-separated Vision language codes")
                }
            default:
                throw ScriptError("Unknown option: \(flag). \(Self.usage)")
            }
        }
        guard probeCenters.isEmpty || (mode == .probe && probeCenters.count <= 4) else {
            throw ScriptError("Pass --probe with one to four --probe-at times")
        }
    }
}

struct ScriptError: LocalizedError {
    let errorDescription: String?

    init(_ message: String) {
        errorDescription = message
    }
}

enum ScanMode: String, Encodable {
    case probe
    case full
}

struct ScanWindow: Encodable {
    let start: Double
    let end: Double

    func sampleCount(fps: Double) throws -> Int {
        let count = (end - start) * fps
        let nearestInteger = count.rounded()
        // Subtracting two times in seconds can leave an exact frame count slightly above an integer.
        let tolerance = 4 * max(count.ulp, max(start.ulp, end.ulp) * fps)
        let rounded = abs(count - nearestInteger) <= tolerance ? nearestInteger : count.rounded(.up)
        guard let samples = Int(exactly: rounded) else {
            throw ScriptError("The sample count is too large for this video and frame rate")
        }
        return max(1, samples)
    }
}

struct Metadata: Encodable {
    let duration: Double
    let fps: Double
    let languages: [String]
    let mode: ScanMode
    let windows: [ScanWindow]
}

struct Detection: Encodable {
    let text: String
    let confidence: Float
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

struct Sample: Encodable {
    let time: Double
    let actualTime: Double
    let detections: [Detection]
}

func writeLine(_ value: some Encodable, encoder: JSONEncoder) throws {
    var data = try encoder.encode(value)
    data.append(0x0A)
    try FileHandle.standardOutput.write(contentsOf: data)
}

func detectText(in image: CGImage, with request: VNRecognizeTextRequest) throws -> [Detection] {
    try VNImageRequestHandler(cgImage: image).perform([request])
    return (request.results ?? []).compactMap { observation in
        guard let candidate = observation.topCandidates(1).first else { return nil }
        let box = observation.boundingBox
        return Detection(
            text: candidate.string,
            confidence: candidate.confidence,
            x: box.minX,
            y: 1 - box.maxY,
            width: box.width,
            height: box.height
        )
    }
}

func scanWindows(start: Double, end: Double, options: Options) throws -> [ScanWindow] {
    let count = 8
    let length = 6.0
    let duration = end - start
    if !options.probeCenters.isEmpty {
        let width = min(duration, length)
        var windows = [ScanWindow]()
        for center in options.probeCenters.sorted() {
            guard start <= center, center <= end else {
                throw ScriptError("--probe-at \(center) is outside the video range \(start)–\(end) seconds")
            }
            let lower = max(start, min(center - width / 2, end - width))
            let upper = min(end, lower + width)
            if let previous = windows.last, lower <= previous.end {
                windows[windows.count - 1] = ScanWindow(start: previous.start, end: max(upper, previous.end))
            } else {
                windows.append(ScanWindow(start: lower, end: upper))
            }
        }
        return windows
    }

    guard options.mode == .probe, duration > Double(count) * length else {
        return [ScanWindow(start: start, end: end)]
    }

    let bin = duration / Double(count)
    var windows = [ScanWindow]()
    for index in 0..<count {
        let midpoint = start + (Double(index) + 0.5) * bin
        let lower = max(midpoint - length / 2, windows.last?.end ?? start)
        windows.append(ScanWindow(start: lower, end: min(end, lower + length)))
    }
    return windows
}

func run(_ options: Options) async throws {
    guard FileManager.default.isReadableFile(atPath: options.input.path) else {
        throw ScriptError("Cannot read video: \(options.input.path)")
    }

    let asset = AVURLAsset(url: options.input)
    guard let video = try await asset.loadTracks(withMediaType: .video).first else {
        throw ScriptError("No decodable video track. Convert the source to H.264 MP4 with ffmpeg and retry.")
    }
    let range = try await video.load(.timeRange)
    let start = max(0, range.start.seconds)
    let end = range.end.seconds
    guard start.isFinite, end.isFinite, start < end else {
        throw ScriptError("The video track has no finite, positive duration")
    }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    let supported = try request.supportedRecognitionLanguages()
    let unsupported = options.languages.filter { !supported.contains($0) }
    guard unsupported.isEmpty else {
        throw ScriptError("Unsupported Vision languages: \(unsupported.joined(separator: ", ")). Available: \(supported.joined(separator: ", "))")
    }
    request.recognitionLanguages = options.languages

    let generator = AVAssetImageGenerator(asset: asset)
    generator.appliesPreferredTrackTransform = true
    generator.requestedTimeToleranceBefore = .zero
    generator.requestedTimeToleranceAfter = .zero

    let encoder = JSONEncoder()
    let windows = try scanWindows(start: start, end: end, options: options)
    let metadata = Metadata(duration: end, fps: options.fps, languages: options.languages, mode: options.mode, windows: windows)
    try writeLine(metadata, encoder: encoder)
    for window in windows {
        let sampleCount = try window.sampleCount(fps: options.fps)
        for index in 0..<sampleCount {
            let intervalStart = window.start + Double(index) / options.fps
            let time = intervalStart + min(1 / options.fps, window.end - intervalStart) / 2
            do {
                let frame = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600_000))
                let detections = try autoreleasepool { try detectText(in: frame.image, with: request) }
                try writeLine(Sample(time: time, actualTime: frame.actualTime.seconds, detections: detections), encoder: encoder)
            } catch {
                throw ScriptError("Frame at \(String(format: "%.3f", time)) s failed: \(error.localizedDescription)")
            }
        }
    }
}

let arguments = Array(CommandLine.arguments.dropFirst())
if arguments == ["--help"] || arguments == ["-h"] {
    print(Options.usage)
} else {
    do {
        try await run(Options(arguments))
    } catch {
        let message = "hard_subtitle_ocr: \(error.localizedDescription)\n"
        FileHandle.standardError.write(Data(message.utf8))
        exit(EXIT_FAILURE)
    }
}
