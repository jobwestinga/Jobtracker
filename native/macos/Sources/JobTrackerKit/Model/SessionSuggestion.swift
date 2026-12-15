import CryptoKit
import Foundation

struct SessionSuggestion: Codable, Equatable, Identifiable {
    let id: String
    let title: String
    let source: String
    let reason: String
    let subject: String?
    let start: String
    let end: String

    static func identity(_ parts: [String]) -> String {
        // Length prefixes keep arbitrary calendar IDs and titles unambiguous.
        let key = parts.map { "\($0.utf8.count):\($0)" }.joined()
        return SHA256.hash(data: Data(key.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    static func timestamp(_ text: String) -> String? {
        guard text.count >= 16, let canonical = LocalTime.canonicalTimestamp(text) else { return nil }
        // Canonicalize equivalent fractional values for identity and comparison.
        let parts = canonical.split(separator: ".", maxSplits: 1)
        guard parts.count == 2, let last = parts[1].lastIndex(where: { $0 != "0" }) else { return String(parts[0]) }
        return "\(parts[0]).\(parts[1][...last])"
    }

    static func matchingSubject(_ name: String?, in subjects: [SubjectDTO]) -> String {
        guard let name, !name.isEmpty else { return "" }
        let matches = subjects.filter { !$0.archived && $0.name.compare(name, options: [.caseInsensitive, .diacriticInsensitive]) == .orderedSame }
        return matches.count == 1 ? matches[0].uid : ""
    }
}

struct ChatSuggestionBatch {
    static let maxBytes = 128 * 1024
    static let maxRows = 100

    private struct Entry: Decodable {
        let title: String
        let subject: String?
        let start: String
        let end: String
        let reason: String
    }

    static func decode(_ data: Data) throws -> [SessionSuggestion] {
        guard data.count <= maxBytes else { throw SuggestionError("A chat batch must be at most 128 KB.") }
        guard let entries = try? JSONDecoder().decode([Entry].self, from: data),
              (1...maxRows).contains(entries.count) else {
            throw SuggestionError("Use a JSON list of up to 100 proposals with title, start, end and reason.")
        }
        return try entries.enumerated().map { index, entry in
            let title = entry.title.trimmingCharacters(in: .whitespacesAndNewlines)
            let reason = entry.reason.trimmingCharacters(in: .whitespacesAndNewlines)
            let subject = entry.subject?.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !title.isEmpty, !reason.isEmpty,
                  let start = SessionSuggestion.timestamp(entry.start),
                  let end = SessionSuggestion.timestamp(entry.end), start < end else {
                throw SuggestionError("Proposal \(index + 1) needs a title, a reason and valid local times in start and end order.")
            }
            let name = (subject?.isEmpty == false ? subject : nil) ?? title
            let id = SessionSuggestion.identity(["chat", name.lowercased(), start, end])
            return SessionSuggestion(id: id, title: title, source: "Chat", reason: reason,
                                     subject: name, start: start, end: end)
        }
    }
}

struct SuggestionError: LocalizedError {
    let errorDescription: String?
    init(_ message: String) { errorDescription = message }
}
