import Foundation

enum ConverterError: LocalizedError {
    case engineNotFound
    case processFailed(String)
    case decodeFailed(String)

    var errorDescription: String? {
        switch self {
        case .engineNotFound:
            return "未找到 Python 转换引擎 (src/capcut2davinci)。"
        case .processFailed(let msg):
            return msg
        case .decodeFailed(let msg):
            return "解析转换引擎输出失败：\(msg)"
        }
    }
}

final class ConverterService: Sendable {
    static let shared = ConverterService()

    private init() {}

    private func resolveEngineSrc() -> String? {
        let fm = FileManager.default
        var candidates: [URL] = []

        if let resURL = Bundle.main.resourceURL {
            candidates.append(resURL)
        }
        if let envRoot = ProcessInfo.processInfo.environment["CAPCUT2DAVINCI_ROOT"] {
            candidates.append(URL(fileURLWithPath: envRoot))
        }
        candidates.append(URL(fileURLWithPath: "/Users/rainbow/Documents/Develop/Capcut2DaVinci"))

        for root in candidates {
            let srcPath = root.appendingPathComponent("src")
            if fm.fileExists(atPath: srcPath.appendingPathComponent("capcut2davinci").path) {
                return srcPath.path
            }
        }
        return nil
    }

    private func resolvePython() -> String {
        let candidates = [
            "/usr/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3"
        ]
        for c in candidates where FileManager.default.isExecutableFile(atPath: c) {
            return c
        }
        return "/usr/bin/env"
    }

    private func runCLI(arguments: [String]) async throws -> Data {
        guard let pythonSrc = resolveEngineSrc() else {
            throw ConverterError.engineNotFound
        }
        let py = resolvePython()

        return try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let proc = Process()
                if py == "/usr/bin/env" {
                    proc.executableURL = URL(fileURLWithPath: py)
                    proc.arguments = ["python3", "-m", "capcut2davinci.cli"] + arguments
                } else {
                    proc.executableURL = URL(fileURLWithPath: py)
                    proc.arguments = ["-m", "capcut2davinci.cli"] + arguments
                }

                var env = ProcessInfo.processInfo.environment
                env["PYTHONPATH"] = pythonSrc
                env["PYTHONIOENCODING"] = "utf-8"
                let existingPath = env["PATH"] ?? "/usr/bin:/bin"
                if !existingPath.contains("/opt/homebrew/bin") {
                    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + existingPath
                }
                proc.environment = env

                let stdoutPipe = Pipe()
                let stderrPipe = Pipe()
                proc.standardOutput = stdoutPipe
                proc.standardError = stderrPipe

                do {
                    try proc.run()
                    let outData = stdoutPipe.fileHandleForReading.readDataToEndOfFile()
                    let errData = stderrPipe.fileHandleForReading.readDataToEndOfFile()
                    proc.waitUntilExit()

                    if proc.terminationStatus != 0 {
                        let rawErr = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "Unknown error"
                        let cleanErr = Self.extractErrorMessage(from: rawErr)
                        continuation.resume(throwing: ConverterError.processFailed(cleanErr))
                        return
                    }
                    continuation.resume(returning: outData)
                } catch {
                    continuation.resume(throwing: error)
                }
            }
        }
    }

    private static func extractErrorMessage(from raw: String) -> String {
        if let data = raw.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let msg = obj["error"] as? String {
            return msg
        }
        return raw
    }

    func listDrafts() async throws -> [DraftSummary] {
        let data = try await runCLI(arguments: ["list", "--json"])
        do {
            return try JSONDecoder().decode([DraftSummary].self, from: data)
        } catch {
            throw ConverterError.decodeFailed(error.localizedDescription)
        }
    }

    func inspectDraft(
        path: String,
        probeMedia: Bool,
        relinkDir: String = "",
        relinkExisting: Bool = false
    ) async throws -> InspectResponse {
        var args = ["inspect", path, "--decrypt"]
        if !probeMedia { args.append("--no-probe") }
        if !relinkDir.isEmpty {
            args.append(contentsOf: ["--relink-dir", relinkDir])
            if relinkExisting { args.append("--relink-existing") }
        }
        let data = try await runCLI(arguments: args)
        do {
            return try JSONDecoder().decode(InspectResponse.self, from: data)
        } catch {
            throw ConverterError.decodeFailed(error.localizedDescription)
        }
    }

    func convertDraft(
        path: String,
        outputDir: String,
        format: String,
        subtitleFormat: String,
        probeMedia: Bool,
        allTimelines: Bool,
        timelineId: String?,
        relinkDir: String = "",
        relinkExisting: Bool = false
    ) async throws -> ConvertResponse {
        var args = [
            "convert",
            path,
            "-o", outputDir,
            "-f", format,
            "--subtitle-format", subtitleFormat,
            "--decrypt",
            "--json-result"
        ]
        if !probeMedia { args.append("--no-probe") }
        if allTimelines {
            args.append("--all-timelines")
        } else if let tid = timelineId, !tid.isEmpty {
            args.append(contentsOf: ["--timeline", tid])
        }
        if !relinkDir.isEmpty {
            args.append(contentsOf: ["--relink-dir", relinkDir])
            if relinkExisting { args.append("--relink-existing") }
        }
        let data = try await runCLI(arguments: args)
        do {
            return try JSONDecoder().decode(ConvertResponse.self, from: data)
        } catch {
            throw ConverterError.decodeFailed(error.localizedDescription)
        }
    }

    func previewRelink(
        draftPath: String,
        xmlPath: String,
        relinkDir: String,
        probeMedia: Bool,
        preserveAudio: Bool
    ) async throws -> RelinkPreviewResponse {
        var args = ["preview-relink", draftPath, "--xml", xmlPath]
        if !probeMedia { args.append("--no-probe") }
        if !relinkDir.isEmpty { args.append(contentsOf: ["--relink-dir", relinkDir]) }
        if !preserveAudio { args.append("--no-preserve-audio") }
        let data = try await runCLI(arguments: args)
        do {
            return try JSONDecoder().decode(RelinkPreviewResponse.self, from: data)
        } catch {
            throw ConverterError.decodeFailed(error.localizedDescription)
        }
    }

    func relinkGradedXml(
        draftPath: String,
        xmlPath: String,
        outputDir: String,
        newDraftName: String,
        relinkDir: String,
        probeMedia: Bool,
        resetTransform: Bool,
        preserveAudio: Bool,
        copyMedia: Bool,
        relinkMode: String
    ) async throws -> RelinkResultResponse {
        var args = ["relink-xml", draftPath, "--xml", xmlPath, "-o", outputDir, "--mode", relinkMode, "--json-result"]
        if !newDraftName.isEmpty { args.append(contentsOf: ["--name", newDraftName]) }
        if !relinkDir.isEmpty { args.append(contentsOf: ["--relink-dir", relinkDir]) }
        if !probeMedia { args.append("--no-probe") }
        if resetTransform { args.append("--reset-transform") }
        if !preserveAudio { args.append("--no-preserve-audio") }
        if copyMedia {
            args.append("--copy-media")
        } else {
            args.append("--no-copy-media")
        }
        let data = try await runCLI(arguments: args)
        do {
            return try JSONDecoder().decode(RelinkResultResponse.self, from: data)
        } catch {
            throw ConverterError.decodeFailed(error.localizedDescription)
        }
    }
}
