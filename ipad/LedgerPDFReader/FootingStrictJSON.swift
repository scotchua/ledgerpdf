import Foundation

enum StrictJSONError: Error {
    case invalid
    case duplicateKey
    case tooLarge
    case tooDeep
}

/// An object whose keys are compared by exact UTF-8 bytes. A duplicate key is a
/// parse error, never "last one wins", because the two readers of a saved
/// session would otherwise be able to see different documents.
struct StrictJSONObject {
    fileprivate(set) var members: [(key: String, value: StrictJSON)] = []

    func value(_ key: String) -> StrictJSON? {
        members.first { $0.key.utf8.elementsEqual(key.utf8) }?.value
    }

    func hasOnlyKeys(_ allowed: Set<String>) -> Bool {
        members.allSatisfy { member in allowed.contains { $0.utf8.elementsEqual(member.key.utf8) } }
    }
}

enum StrictJSON {
    case null
    case bool(Bool)
    case int(Int64)
    case double(Double)
    case string(String)
    case array([StrictJSON])
    case object(StrictJSONObject)

    var objectValue: StrictJSONObject? { if case .object(let value) = self { return value }; return nil }
    var arrayValue: [StrictJSON]? { if case .array(let value) = self { return value }; return nil }
    var stringValue: String? { if case .string(let value) = self { return value }; return nil }
    /// Only a JSON integer. A boolean or a float spelling such as `2.0` is not one.
    var intValue: Int64? { if case .int(let value) = self { return value }; return nil }
}

struct StrictJSONDocument {
    let root: StrictJSON
    let nativeSessionEncoding: Bool
    /// Exact byte range of every top-level member's value, in file order.
    let topLevelRanges: [(key: String, range: Range<Int>)]
}

/// A bounded, strict reader for untrusted embedded sessions. It never decodes a
/// number through a native serializer: integers stay integers and finite floats
/// are checked, so Python-written spellings (`250.0`, `1e-05`, `é`) survive.
enum StrictJSONParser {
    static let maximumDepth = 64
    static let maximumValues = 1_000_000

    static func parse(_ bytes: [UInt8]) throws -> StrictJSONDocument {
        var parser = Parser(bytes: bytes)
        let root = try parser.parseDocument()
        return StrictJSONDocument(root: root, nativeSessionEncoding: parser.nativeSessionEncoding,
                                  topLevelRanges: parser.topLevel)
    }

    private struct Parser {
        let bytes: [UInt8]
        var index = 0
        var values = 0
        var topLevel: [(key: String, range: Range<Int>)] = []
        var readingSession = false
        var nativeSessionEncoding = true

        init(bytes: [UInt8]) { self.bytes = bytes }

        mutating func skipSpace() {
            let start = index
            while index < bytes.count,
                  bytes[index] == 0x20 || bytes[index] == 0x0A ||
                  bytes[index] == 0x0D || bytes[index] == 0x09 { index += 1 }
            if readingSession && start != index { nativeSessionEncoding = false }
        }

        mutating func parseDocument() throws -> StrictJSON {
            skipSpace()
            let root = try parseValue(depth: 0)
            skipSpace()
            guard index == bytes.count, case .object = root else { throw StrictJSONError.invalid }
            return root
        }

        mutating func parseValue(depth: Int) throws -> StrictJSON {
            guard depth <= StrictJSONParser.maximumDepth else { throw StrictJSONError.tooDeep }
            values += 1
            guard values <= StrictJSONParser.maximumValues else { throw StrictJSONError.tooLarge }
            if values & 0xFFF == 0 { try Task.checkCancellation() }
            guard index < bytes.count else { throw StrictJSONError.invalid }
            switch bytes[index] {
            case 0x7B: return try parseObject(depth: depth)
            case 0x5B: return try parseArray(depth: depth)
            case 0x22: return .string(try parseString())
            case 0x74: try literal("true"); return .bool(true)
            case 0x66: try literal("false"); return .bool(false)
            case 0x6E: try literal("null"); return .null
            default: return try parseNumber()
            }
        }

        mutating func literal(_ word: String) throws {
            let expected = Array(word.utf8)
            guard index + expected.count <= bytes.count,
                  Array(bytes[index..<index + expected.count]) == expected else {
                throw StrictJSONError.invalid
            }
            index += expected.count
        }

        mutating func parseObject(depth: Int) throws -> StrictJSON {
            index += 1
            var object = StrictJSONObject()
            var seen = Set<[UInt8]>()
            skipSpace()
            if index < bytes.count, bytes[index] == 0x7D {
                index += 1
                return .object(object)
            }
            while true {
                skipSpace()
                guard index < bytes.count, bytes[index] == 0x22 else { throw StrictJSONError.invalid }
                let key = try parseString()
                guard seen.insert(Array(key.utf8)).inserted else { throw StrictJSONError.duplicateKey }
                if readingSession, let previous = object.members.last?.key,
                   !previous.utf8.lexicographicallyPrecedes(key.utf8) { nativeSessionEncoding = false }
                skipSpace()
                guard index < bytes.count, bytes[index] == 0x3A else { throw StrictJSONError.invalid }
                index += 1
                skipSpace()
                let start = index
                if depth == 0 { readingSession = key.utf8.elementsEqual("session".utf8) }
                let value = try parseValue(depth: depth + 1)
                if depth == 0 {
                    readingSession = false
                    topLevel.append((key, start..<index))
                }
                object.members.append((key, value))
                skipSpace()
                guard index < bytes.count else { throw StrictJSONError.invalid }
                if bytes[index] == 0x2C { index += 1; continue }
                if bytes[index] == 0x7D { index += 1; return .object(object) }
                throw StrictJSONError.invalid
            }
        }

        mutating func parseArray(depth: Int) throws -> StrictJSON {
            index += 1
            var items: [StrictJSON] = []
            skipSpace()
            if index < bytes.count, bytes[index] == 0x5D {
                index += 1
                return .array(items)
            }
            while true {
                skipSpace()
                items.append(try parseValue(depth: depth + 1))
                skipSpace()
                guard index < bytes.count else { throw StrictJSONError.invalid }
                if bytes[index] == 0x2C { index += 1; continue }
                if bytes[index] == 0x5D { index += 1; return .array(items) }
                throw StrictJSONError.invalid
            }
        }

        mutating func hex4() throws -> UInt32 {
            guard index + 4 <= bytes.count else { throw StrictJSONError.invalid }
            var value: UInt32 = 0
            for _ in 0..<4 {
                let byte = bytes[index]
                let digit: UInt32
                switch byte {
                case 0x30...0x39: digit = UInt32(byte - 0x30)
                case 0x41...0x46:
                    if readingSession { nativeSessionEncoding = false }
                    digit = UInt32(byte - 0x41 + 10)
                case 0x61...0x66: digit = UInt32(byte - 0x61 + 10)
                default: throw StrictJSONError.invalid
                }
                value = value * 16 + digit
                index += 1
            }
            return value
        }

        /// The whole buffer was verified as UTF-8 before parsing, so a literal run
        /// can be decoded directly. Escapes are decoded here; a lone surrogate
        /// cannot be represented faithfully and is refused rather than repaired.
        mutating func parseString() throws -> String {
            index += 1
            var scalars = String.UnicodeScalarView()
            var runStart = index
            func flush(_ parser: Parser, upTo end: Int) {
                if end > runStart {
                    scalars.append(contentsOf: String(decoding: parser.bytes[runStart..<end], as: UTF8.self).unicodeScalars)
                }
            }
            while true {
                guard index < bytes.count else { throw StrictJSONError.invalid }
                let byte = bytes[index]
                if byte == 0x22 {
                    flush(self, upTo: index)
                    index += 1
                    return String(scalars)
                }
                if byte < 0x20 { throw StrictJSONError.invalid }
                if readingSession && byte >= 0x7F { nativeSessionEncoding = false }
                if byte != 0x5C { index += 1; continue }
                flush(self, upTo: index)
                index += 1
                guard index < bytes.count else { throw StrictJSONError.invalid }
                let escape = bytes[index]
                index += 1
                switch escape {
                case 0x22: scalars.append("\"")
                case 0x5C: scalars.append("\\")
                case 0x2F:
                    if readingSession { nativeSessionEncoding = false }
                    scalars.append("/")
                case 0x62: scalars.append("\u{08}")
                case 0x66: scalars.append("\u{0C}")
                case 0x6E: scalars.append("\n")
                case 0x72: scalars.append("\r")
                case 0x74: scalars.append("\t")
                case 0x75:
                    let first = try hex4()
                    if readingSession && first < 0x7F &&
                        (first >= 0x20 || [8, 9, 10, 12, 13].contains(first)) { nativeSessionEncoding = false }
                    if (0xD800...0xDBFF).contains(first) {
                        guard index + 2 <= bytes.count, bytes[index] == 0x5C, bytes[index + 1] == 0x75 else {
                            throw StrictJSONError.invalid
                        }
                        index += 2
                        let second = try hex4()
                        guard (0xDC00...0xDFFF).contains(second),
                              let scalar = Unicode.Scalar(0x10000 + ((first - 0xD800) << 10) + (second - 0xDC00)) else {
                            throw StrictJSONError.invalid
                        }
                        scalars.append(scalar)
                    } else if (0xDC00...0xDFFF).contains(first) {
                        throw StrictJSONError.invalid
                    } else if let scalar = Unicode.Scalar(first) {
                        scalars.append(scalar)
                    } else {
                        throw StrictJSONError.invalid
                    }
                default: throw StrictJSONError.invalid
                }
                runStart = index
            }
        }

        func isDigit(_ byte: UInt8) -> Bool { byte >= 0x30 && byte <= 0x39 }

        mutating func digits() -> Int {
            var count = 0
            while index < bytes.count, isDigit(bytes[index]) { index += 1; count += 1 }
            return count
        }

        mutating func parseNumber() throws -> StrictJSON {
            let start = index
            if bytes[index] == 0x2D { index += 1 }
            guard index < bytes.count else { throw StrictJSONError.invalid }
            if bytes[index] == 0x30 {
                index += 1
            } else if bytes[index] >= 0x31 && bytes[index] <= 0x39 {
                _ = digits()
            } else {
                throw StrictJSONError.invalid
            }
            var integral = true
            if index < bytes.count, bytes[index] == 0x2E {
                integral = false
                index += 1
                guard digits() > 0 else { throw StrictJSONError.invalid }
            }
            if index < bytes.count, bytes[index] == 0x65 || bytes[index] == 0x45 {
                integral = false
                index += 1
                if index < bytes.count, bytes[index] == 0x2B || bytes[index] == 0x2D { index += 1 }
                guard digits() > 0 else { throw StrictJSONError.invalid }
            }
            guard index - start <= 400 else { throw StrictJSONError.invalid }
            let text = String(decoding: bytes[start..<index], as: UTF8.self)
            if readingSession && text == "-0" { nativeSessionEncoding = false }
            if integral, let value = Int64(text) { return .int(value) }
            guard let value = Double(text), value.isFinite else { throw StrictJSONError.invalid }
            if readingSession && !integral {
                let magnitude = abs(value)
                let scientific = magnitude != 0 && (magnitude < 1e-4 || magnitude >= 1e16)
                if text != String(value) || text.contains("e") != scientific { nativeSessionEncoding = false }
            }
            return .double(value)
        }
    }
}
