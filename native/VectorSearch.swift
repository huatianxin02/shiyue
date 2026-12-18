import Foundation
import Accelerate
import SQLite3

struct QueryRequest: Decodable {
    let cmd: String?
    let model_id: Int64?
    let dim: Int?
    let query: [Float]?
    let allowed_seqs: [Int64]?
    let top_k: Int?
    let min_score: Float?
}

struct Hit: Encodable {
    let seq: Int64
    let score: Float
}

struct QueryResponse: Encodable {
    let hits: [Hit]
    let scanned: Int
    let elapsed_ms: Double
    let cached: Bool?
}

struct ErrorResponse: Encodable {
    let error: String
}

struct StatusResponse: Encodable {
    let ok: Bool
    let data_version: Int64?
    let rows: Int?
}

private func writeJSON<T: Encodable>(_ value: T) {
    let encoder = JSONEncoder()
    if let data = try? encoder.encode(value), let line = String(data: data, encoding: .utf8) {
        print(line)
        fflush(stdout)
    }
}

private func normalize(_ vec: [Float]) -> [Float] {
    var sumSq: Float = 0
    vDSP_svesq(vec, 1, &sumSq, vDSP_Length(vec.count))
    let norm = sqrtf(sumSq)
    if norm <= 1e-12 {
        return vec
    }
    var inv = 1.0 / norm
    var out = [Float](repeating: 0, count: vec.count)
    vDSP_vsmul(vec, 1, &inv, &out, 1, vDSP_Length(vec.count))
    return out
}

private func openReadOnlyDB(_ path: String) -> OpaquePointer? {
    func tryOpen(_ flags: Int32) -> OpaquePointer? {
        var db: OpaquePointer?
        if sqlite3_open_v2(path, &db, flags, nil) != SQLITE_OK {
            if let db { sqlite3_close(db) }
            return nil
        }
        sqlite3_busy_timeout(db, 3000)
        sqlite3_exec(db, "PRAGMA query_only=ON;", nil, nil, nil)
        var stmt: OpaquePointer?
        let rc = sqlite3_prepare_v2(db, "SELECT 1 FROM sqlite_master LIMIT 1;", -1, &stmt, nil)
        if let stmt { sqlite3_finalize(stmt) }
        if rc == SQLITE_OK {
            return db
        }
        sqlite3_close(db)
        return nil
    }
    if let ro = tryOpen(SQLITE_OPEN_READONLY | SQLITE_OPEN_NOMUTEX) {
        return ro
    }
    // Apple libsqlite3 refuses SQLITE_OPEN_READONLY on a WAL DB when no -shm file exists yet;
    // open without CREATE and lock down writes with PRAGMA query_only=ON.
    return tryOpen(SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOMUTEX)
}

private func queryDataVersion(_ db: OpaquePointer) -> Int64 {
    var stmt: OpaquePointer?
    defer { if let stmt { sqlite3_finalize(stmt) } }
    if sqlite3_prepare_v2(db, "PRAGMA data_version;", -1, &stmt, nil) == SQLITE_OK {
        if sqlite3_step(stmt) == SQLITE_ROW {
            return sqlite3_column_int64(stmt, 0)
        }
    }
    return -1
}

private func zeroOut(_ arr: inout [Int8]) {
    if arr.isEmpty { return }
    arr.withUnsafeMutableBytes { buf in
        if let base = buf.baseAddress {
            memset(base, 0, buf.count)
        }
    }
    arr.removeAll(keepingCapacity: false)
}

private func zeroOut(_ arr: inout [Float]) {
    if arr.isEmpty { return }
    arr.withUnsafeMutableBytes { buf in
        if let base = buf.baseAddress {
            memset(base, 0, buf.count)
        }
    }
    arr.removeAll(keepingCapacity: false)
}

final class VectorEngine {
    let dbPath: String
    let daemonMode: Bool
    private var db: OpaquePointer?

    // Cached contiguous matrix for daemon mode (zeroed on data_version change or exit)
    private var cachedModelId: Int64 = -1
    private var cachedDim: Int = 0
    private var cachedDataVersion: Int64 = -1
    private var cachedSeqs: [Int64] = []
    private var cachedScales: [Float] = []
    private var cachedVecs: [Int8] = []
    private var seqToIdx: [Int64: Int] = [:]

    // Reusable 2 MB streaming scratch buffers
    private var floatBuf: [Float] = []
    private var dotBuf: [Float] = []
    private var scaleBuf: [Float] = []

    init(dbPath: String, daemonMode: Bool) {
        self.dbPath = dbPath
        self.daemonMode = daemonMode
    }

    deinit {
        clearCache()
        if let db { sqlite3_close(db) }
    }

    func clearCache() {
        zeroOut(&cachedVecs)
        zeroOut(&cachedScales)
        cachedSeqs.removeAll(keepingCapacity: false)
        seqToIdx.removeAll(keepingCapacity: false)
        cachedModelId = -1
        cachedDim = 0
        cachedDataVersion = -1
    }

    private func ensureDB() -> OpaquePointer? {
        if let db { return db }
        db = openReadOnlyDB(dbPath)
        return db
    }

    private func ensureScratch(chunkRows: Int, dim: Int) {
        let neededFloats = chunkRows * dim
        if floatBuf.count < neededFloats {
            floatBuf = [Float](repeating: 0, count: neededFloats)
        }
        if dotBuf.count < chunkRows {
            dotBuf = [Float](repeating: 0, count: chunkRows)
        }
        if scaleBuf.count < chunkRows {
            scaleBuf = [Float](repeating: 0, count: chunkRows)
        }
    }

    private func loadCache(db: OpaquePointer, modelId: Int64, dim: Int, version: Int64) {
        clearCache()
        var stmt: OpaquePointer?
        defer { if let stmt { sqlite3_finalize(stmt) } }
        let sql = "SELECT passage_seq, scale, vec FROM passage_vectors WHERE model_id=? ORDER BY passage_seq ASC;"
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return }
        sqlite3_bind_int64(stmt, 1, modelId)

        var seqs: [Int64] = []
        var scales: [Float] = []
        var vecs: [Int8] = []
        var map: [Int64: Int] = [:]

        while sqlite3_step(stmt) == SQLITE_ROW {
            let seq = sqlite3_column_int64(stmt, 0)
            let scale = Float(sqlite3_column_double(stmt, 1))
            guard let rawPtr = sqlite3_column_blob(stmt, 2) else { continue }
            let byteCount = Int(sqlite3_column_bytes(stmt, 2))
            guard byteCount == dim else { continue }
            let idx = seqs.count
            seqs.append(seq)
            scales.append(scale)
            map[seq] = idx
            let typed = rawPtr.assumingMemoryBound(to: Int8.self)
            vecs.append(contentsOf: UnsafeBufferPointer(start: typed, count: dim))
        }

        cachedModelId = modelId
        cachedDim = dim
        cachedDataVersion = version
        cachedSeqs = seqs
        cachedScales = scales
        cachedVecs = vecs
        seqToIdx = map
    }

    func handle(_ req: QueryRequest) {
        if let cmd = req.cmd {
            switch cmd {
            case "ping":
                let v = ensureDB().map { queryDataVersion($0) }
                writeJSON(StatusResponse(ok: true, data_version: v, rows: cachedSeqs.count))
                return
            case "reload":
                clearCache()
                writeJSON(StatusResponse(ok: true, data_version: nil, rows: 0))
                return
            case "quit":
                clearCache()
                writeJSON(StatusResponse(ok: true, data_version: nil, rows: 0))
                exit(0)
            default:
                writeJSON(ErrorResponse(error: "unsupported command"))
                return
            }
        }

        guard let modelId = req.model_id,
              let dim = req.dim, dim > 0, dim <= 4096,
              let rawQuery = req.query, rawQuery.count == dim,
              let allowedSeqs = req.allowed_seqs else {
            writeJSON(ErrorResponse(error: "invalid query parameters"))
            return
        }
        let topK = max(1, min(req.top_k ?? 40, 2000))
        let minScore = req.min_score ?? -1.0

        if allowedSeqs.isEmpty {
            writeJSON(QueryResponse(hits: [], scanned: 0, elapsed_ms: 0.0, cached: daemonMode ? true : nil))
            return
        }

        guard let db = ensureDB() else {
            writeJSON(ErrorResponse(error: "unable to open database"))
            return
        }

        let start = DispatchTime.now().uptimeNanoseconds
        let query = normalize(rawQuery)

        if daemonMode {
            let version = queryDataVersion(db)
            let cacheHit = (cachedModelId == modelId && cachedDim == dim && cachedDataVersion == version && version >= 0)
            if !cacheHit {
                loadCache(db: db, modelId: modelId, dim: dim, version: version)
            }
            let (hits, scanned) = scoreCached(query: query, dim: dim, allowedSeqs: allowedSeqs, topK: topK, minScore: minScore)
            let elapsed = Double(DispatchTime.now().uptimeNanoseconds - start) / 1_000_000.0
            writeJSON(QueryResponse(hits: hits, scanned: scanned, elapsed_ms: (elapsed * 1000).rounded() / 1000, cached: cacheHit))
        } else {
            let (hits, scanned) = scoreOneshot(db: db, modelId: modelId, dim: dim, query: query, allowedSeqs: allowedSeqs, topK: topK, minScore: minScore)
            let elapsed = Double(DispatchTime.now().uptimeNanoseconds - start) / 1_000_000.0
            writeJSON(QueryResponse(hits: hits, scanned: scanned, elapsed_ms: (elapsed * 1000).rounded() / 1000, cached: false))
        }
    }

    private func scoreCached(query: [Float], dim: Int, allowedSeqs: [Int64], topK: Int, minScore: Float) -> ([Hit], Int) {
        let total = cachedSeqs.count
        if total == 0 { return ([], 0) }

        let chunkRows = max(1, (2 * 1024 * 1024) / (dim * MemoryLayout<Float>.size))
        ensureScratch(chunkRows: chunkRows, dim: dim)

        var hits: [Hit] = []
        hits.reserveCapacity(min(topK * 2, 256))

        // Fast path: check if all cached rows are allowed
        var allAllowed = false
        if allowedSeqs.count >= total {
            let allowedSet = Set(allowedSeqs)
            if allowedSet.count >= total {
                allAllowed = cachedSeqs.allSatisfy { allowedSet.contains($0) }
            }
        }

        if allAllowed {
            var offset = 0
            cachedVecs.withUnsafeBufferPointer { vecBuf in
                cachedScales.withUnsafeBufferPointer { scBuf in
                    guard let vecBase = vecBuf.baseAddress, let scBase = scBuf.baseAddress else { return }
                    while offset < total {
                        let rows = min(chunkRows, total - offset)
                        let elemCount = rows * dim
                        vDSP_vflt8(vecBase.advanced(by: offset * dim), 1, &floatBuf, 1, vDSP_Length(elemCount))
                        cblas_sgemv(
                            CblasRowMajor, CblasNoTrans,
                            Int32(rows), Int32(dim),
                            1.0, floatBuf, Int32(dim),
                            query, 1,
                            0.0, &dotBuf, 1
                        )
                        vDSP_vmul(dotBuf, 1, scBase.advanced(by: offset), 1, &dotBuf, 1, vDSP_Length(rows))
                        for i in 0..<rows {
                            let s = dotBuf[i]
                            if s >= minScore {
                                hits.append(Hit(seq: cachedSeqs[offset + i], score: s))
                            }
                        }
                        offset += rows
                    }
                }
            }
            return (topKHits(hits, topK: topK), total)
        }

        // Filtered path: gather deduplicated indices in ascending order for sequential memory access
        var seen = Set<Int>()
        seen.reserveCapacity(min(allowedSeqs.count, total))
        var indices: [Int] = []
        indices.reserveCapacity(min(allowedSeqs.count, total))
        for seq in allowedSeqs {
            if let idx = seqToIdx[seq], seen.insert(idx).inserted {
                indices.append(idx)
            }
        }
        if indices.isEmpty { return ([], 0) }
        indices.sort()

        let scanned = indices.count
        var offset = 0
        cachedVecs.withUnsafeBufferPointer { vecBuf in
            guard let vecBase = vecBuf.baseAddress else { return }
            while offset < scanned {
                let rows = min(chunkRows, scanned - offset)
                floatBuf.withUnsafeMutableBufferPointer { fBuf in
                    guard let fBase = fBuf.baseAddress else { return }
                    for i in 0..<rows {
                        let idx = indices[offset + i]
                        vDSP_vflt8(vecBase.advanced(by: idx * dim), 1, fBase.advanced(by: i * dim), 1, vDSP_Length(dim))
                        scaleBuf[i] = cachedScales[idx]
                    }
                }
                cblas_sgemv(
                    CblasRowMajor, CblasNoTrans,
                    Int32(rows), Int32(dim),
                    1.0, floatBuf, Int32(dim),
                    query, 1,
                    0.0, &dotBuf, 1
                )
                vDSP_vmul(dotBuf, 1, scaleBuf, 1, &dotBuf, 1, vDSP_Length(rows))
                for i in 0..<rows {
                    let s = dotBuf[i]
                    if s >= minScore {
                        hits.append(Hit(seq: cachedSeqs[indices[offset + i]], score: s))
                    }
                }
                offset += rows
            }
        }
        return (topKHits(hits, topK: topK), scanned)
    }

    private func scoreOneshot(db: OpaquePointer, modelId: Int64, dim: Int, query: [Float], allowedSeqs: [Int64], topK: Int, minScore: Float) -> ([Hit], Int) {
        let allowedSet = Set(allowedSeqs)
        let chunkRows = max(1, (2 * 1024 * 1024) / (dim * MemoryLayout<Float>.size))
        ensureScratch(chunkRows: chunkRows, dim: dim)

        var batchSeqs = [Int64](repeating: 0, count: chunkRows)
        var batchCount = 0
        var scanned = 0
        var hits: [Hit] = []
        hits.reserveCapacity(min(topK * 2, 256))

        func flushBatch() {
            if batchCount == 0 { return }
            cblas_sgemv(
                CblasRowMajor, CblasNoTrans,
                Int32(batchCount), Int32(dim),
                1.0, floatBuf, Int32(dim),
                query, 1,
                0.0, &dotBuf, 1
            )
            vDSP_vmul(dotBuf, 1, scaleBuf, 1, &dotBuf, 1, vDSP_Length(batchCount))
            for i in 0..<batchCount {
                let s = dotBuf[i]
                if s >= minScore {
                    hits.append(Hit(seq: batchSeqs[i], score: s))
                }
            }
            scanned += batchCount
            batchCount = 0
        }

        let uniqueSorted = allowedSet.sorted()
        if uniqueSorted.count <= 500 {
            let placeholders = Array(repeating: "?", count: uniqueSorted.count).joined(separator: ",")
            let sql = "SELECT passage_seq, scale, vec FROM passage_vectors WHERE model_id=? AND passage_seq IN (\(placeholders));"
            var stmt: OpaquePointer?
            defer { if let stmt { sqlite3_finalize(stmt) } }
            guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return ([], 0) }
            sqlite3_bind_int64(stmt, 1, modelId)
            for (i, seq) in uniqueSorted.enumerated() {
                sqlite3_bind_int64(stmt, Int32(i + 2), seq)
            }
            while sqlite3_step(stmt) == SQLITE_ROW {
                let seq = sqlite3_column_int64(stmt, 0)
                let scale = Float(sqlite3_column_double(stmt, 1))
                guard let rawPtr = sqlite3_column_blob(stmt, 2) else { continue }
                let byteCount = Int(sqlite3_column_bytes(stmt, 2))
                guard byteCount == dim else { continue }
                let typed = rawPtr.assumingMemoryBound(to: Int8.self)
                floatBuf.withUnsafeMutableBufferPointer { fBuf in
                    if let fBase = fBuf.baseAddress {
                        vDSP_vflt8(typed, 1, fBase.advanced(by: batchCount * dim), 1, vDSP_Length(dim))
                    }
                }
                scaleBuf[batchCount] = scale
                batchSeqs[batchCount] = seq
                batchCount += 1
                if batchCount == chunkRows { flushBatch() }
            }
            flushBatch()
        } else {
            let sql = "SELECT passage_seq, scale, vec FROM passage_vectors WHERE model_id=?;"
            var stmt: OpaquePointer?
            defer { if let stmt { sqlite3_finalize(stmt) } }
            guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return ([], 0) }
            sqlite3_bind_int64(stmt, 1, modelId)
            while sqlite3_step(stmt) == SQLITE_ROW {
                let seq = sqlite3_column_int64(stmt, 0)
                if !allowedSet.contains(seq) { continue }
                let scale = Float(sqlite3_column_double(stmt, 1))
                guard let rawPtr = sqlite3_column_blob(stmt, 2) else { continue }
                let byteCount = Int(sqlite3_column_bytes(stmt, 2))
                guard byteCount == dim else { continue }
                let typed = rawPtr.assumingMemoryBound(to: Int8.self)
                floatBuf.withUnsafeMutableBufferPointer { fBuf in
                    if let fBase = fBuf.baseAddress {
                        vDSP_vflt8(typed, 1, fBase.advanced(by: batchCount * dim), 1, vDSP_Length(dim))
                    }
                }
                scaleBuf[batchCount] = scale
                batchSeqs[batchCount] = seq
                batchCount += 1
                if batchCount == chunkRows { flushBatch() }
            }
            flushBatch()
        }

        // Zero scratch buffer before exit
        zeroOut(&floatBuf)
        zeroOut(&dotBuf)
        zeroOut(&scaleBuf)
        return (topKHits(hits, topK: topK), scanned)
    }

    private func topKHits(_ hits: [Hit], topK: Int) -> [Hit] {
        if hits.isEmpty { return [] }
        let sorted = hits.sorted { a, b in
            if a.score != b.score { return a.score > b.score }
            return a.seq < b.seq
        }
        return Array(sorted.prefix(topK))
    }
}

let args = CommandLine.arguments
guard args.count == 3, (args[1] == "--daemon" || args[1] == "--oneshot") else {
    fputs("Usage: VectorSearch (--daemon|--oneshot) <db_path>\n", stderr)
    exit(2)
}

let isDaemon = (args[1] == "--daemon")
let engine = VectorEngine(dbPath: args[2], daemonMode: isDaemon)
let decoder = JSONDecoder()

if isDaemon {
    while let line = readLine() {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { continue }
        guard let data = trimmed.data(using: .utf8),
              let req = try? decoder.decode(QueryRequest.self, from: data) else {
            writeJSON(ErrorResponse(error: "invalid json"))
            continue
        }
        engine.handle(req)
    }
    engine.clearCache()
} else {
    if let line = readLine(), let data = line.data(using: .utf8),
       let req = try? decoder.decode(QueryRequest.self, from: data) {
        engine.handle(req)
    } else {
        writeJSON(ErrorResponse(error: "invalid json"))
        exit(1)
    }
}
