// Serves the Mac's cameras to the ClassVision server over a local port:
//   GET /cameras                      JSON list: id, name, kind (built-in / iPhone / external)
//   GET /camera/<id>.mjpg             live MJPEG stream
//   GET /camera/<id>/snapshot.jpg     one frame
//
// Why: since macOS 14 an iPhone used as a camera (Continuity Camera) is only visible to apps that
// opt in (NSCameraUseContinuityCameraDeviceType in Info.plist) and look for it explicitly. OpenCV
// does neither, so the server could never see the phone. This app can, and passes the frames on.

import AVFoundation
import CoreImage
import Foundation
import Network

final class CameraBridge {
    let port: UInt16
    private let queue = DispatchQueue(label: "camera-bridge")
    private var listener: NWListener?
    private var streams: [String: DeviceStream] = [:]  // by device id; only used on `queue`

    init(port: UInt16) { self.port = port }

    func start() throws {
        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true
        params.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: port)!)
        let listener = try NWListener(using: params)
        listener.newConnectionHandler = { [weak self] conn in self?.accept(conn) }
        listener.start(queue: queue)
        self.listener = listener
    }

    static func devices() -> [AVCaptureDevice] {
        AVCaptureDevice.DiscoverySession(deviceTypes: [.builtInWideAngleCamera, .continuityCamera, .external],
                                         mediaType: .video, position: .unspecified).devices
    }

    static func kind(_ device: AVCaptureDevice) -> String {
        switch device.deviceType {
        case .continuityCamera: return "iPhone"
        case .builtInWideAngleCamera: return "built-in"
        default: return "external"
        }
    }

    // MARK: HTTP

    private func accept(_ conn: NWConnection) {
        conn.start(queue: queue)
        readRequest(conn, Data())
    }

    private func readRequest(_ conn: NWConnection, _ buffer: Data) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 16384) { [weak self] data, _, done, error in
            guard let self else { return }
            var buf = buffer
            if let data { buf.append(data) }
            if let end = buf.range(of: Data("\r\n\r\n".utf8)) {
                let head = String(decoding: buf[..<end.lowerBound], as: UTF8.self)
                self.route(conn, head.components(separatedBy: "\r\n").first ?? "")
            } else if error == nil, !done, buf.count < 65536 {
                self.readRequest(conn, buf)
            } else {
                conn.cancel()
            }
        }
    }

    private func route(_ conn: NWConnection, _ requestLine: String) {
        let parts = requestLine.split(separator: " ")
        guard parts.count >= 2, parts[0] == "GET" else {
            return reply(conn, "405 Method Not Allowed", "text/plain", Data("GET only".utf8))
        }
        let path = String(parts[1].split(separator: "?").first ?? "")
        let seg = path.split(separator: "/").map { String($0).removingPercentEncoding ?? String($0) }
        if seg == ["cameras"] {
            let list: [[String: Any]] = Self.devices().map {
                ["id": $0.uniqueID, "name": $0.localizedName, "kind": Self.kind($0), "suspended": $0.isSuspended]
            }
            return reply(conn, "200 OK", "application/json", (try? JSONSerialization.data(withJSONObject: list)) ?? Data("[]".utf8))
        }
        if seg.count == 2, seg[0] == "camera", seg[1].hasSuffix(".mjpg") {
            return stream(conn, id: String(seg[1].dropLast(5)))
        }
        if seg.count == 3, seg[0] == "camera", seg[2] == "snapshot.jpg" {
            return snapshot(conn, id: seg[1], attempt: 0)
        }
        reply(conn, "404 Not Found", "text/plain", Data("not found".utf8))
    }

    private func reply(_ conn: NWConnection, _ status: String, _ type: String, _ body: Data) {
        var data = Data("HTTP/1.1 \(status)\r\nContent-Type: \(type)\r\nContent-Length: \(body.count)\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".utf8)
        data.append(body)
        conn.send(content: data, completion: .contentProcessed { _ in conn.cancel() })
    }

    /// "iphone" means whichever iPhone is offered as a camera right now (its id can change when it is re-added).
    static func resolve(_ id: String) -> String? {
        guard id == "iphone" else { return id }
        return devices().first { $0.deviceType == .continuityCamera }?.uniqueID
    }

    private func deviceStream(_ requested: String) -> DeviceStream? {
        guard let id = Self.resolve(requested) else { return nil }
        if let s = streams[id] { return s }
        guard let device = AVCaptureDevice(uniqueID: id),
              let s = DeviceStream(device: device, queue: queue, onStop: { [weak self] stopped in
                  if self?.streams[id] === stopped { self?.streams[id] = nil }
              })
        else { return nil }
        streams[id] = s
        return s
    }

    static let pausedMessage = "The iPhone camera is paused. Lock the iPhone and stand it still in landscape near the Mac, or connect it with a cable."

    private func stream(_ conn: NWConnection, id: String) {
        if let real = Self.resolve(id), let device = AVCaptureDevice(uniqueID: real), device.isSuspended {
            return reply(conn, "503 Service Unavailable", "text/plain", Data(Self.pausedMessage.utf8))
        }
        guard let s = deviceStream(id) else {
            let text = id == "iphone"
                ? "No iPhone is offered as a camera right now. Bring it near the Mac, or connect it with a cable (needed once after tapping Disconnect on the iPhone)."
                : "This camera is not connected. Connect it, or choose another one on the Camera page."
            return reply(conn, "404 Not Found", "text/plain", Data(text.utf8))
        }
        let head = "HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n"
        conn.send(content: Data(head.utf8), completion: .contentProcessed { error in
            if error == nil { s.add(conn) } else { conn.cancel() }
        })
    }

    private func snapshot(_ conn: NWConnection, id: String, attempt: Int) {
        guard let s = deviceStream(id) else { return reply(conn, "404 Not Found", "text/plain", Data("camera not available".utf8)) }
        s.touch()
        if let jpeg = s.latest, s.isFresh { return reply(conn, "200 OK", "image/jpeg", jpeg) }
        if attempt >= 80 {
            let paused = Self.resolve(id).flatMap { AVCaptureDevice(uniqueID: $0) }?.isSuspended ?? false
            return reply(conn, paused ? "503 Service Unavailable" : "504 Gateway Timeout", "text/plain",
                         Data((paused ? Self.pausedMessage : "No picture from the camera.").utf8))
        }
        queue.asyncAfter(deadline: .now() + 0.1) { self.snapshot(conn, id: id, attempt: attempt + 1) }
    }
}

/// One running camera: frames are JPEG-encoded and sent to every connected viewer.
/// The camera stops 10 seconds after the last viewer leaves.
final class DeviceStream: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    private let session = AVCaptureSession()
    private let output = AVCaptureVideoDataOutput()
    private let captureQueue = DispatchQueue(label: "camera-capture")
    private let queue: DispatchQueue  // the bridge queue: viewers and the latest frame live there
    private let encoder = CIContext()
    private var viewers: [ObjectIdentifier: (conn: NWConnection, busy: Bool)] = [:]
    private(set) var latest: Data?
    private var lastUse = Date()
    private var lastFrameAt = Date.distantPast
    private let startedAt = Date()
    private var stopped = false
    private var watchdog: DispatchSourceTimer?
    private var observers: [NSObjectProtocol] = []
    private let onStop: (DeviceStream) -> Void

    /// A frame arrived in the last 2 seconds.
    var isFresh: Bool { Date().timeIntervalSince(lastFrameAt) < 2 }

    init?(device: AVCaptureDevice, queue: DispatchQueue, onStop: @escaping (DeviceStream) -> Void) {
        self.queue = queue
        self.onStop = onStop
        super.init()
        guard let input = try? AVCaptureDeviceInput(device: device) else { return nil }
        session.beginConfiguration()
        session.sessionPreset = session.canSetSessionPreset(.hd1920x1080) ? .hd1920x1080 : .high
        guard session.canAddInput(input) else { return nil }
        session.addInput(input)
        output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
        output.alwaysDiscardsLateVideoFrames = true
        output.setSampleBufferDelegate(self, queue: captureQueue)
        guard session.canAddOutput(output) else { return nil }
        session.addOutput(output)
        session.commitConfiguration()
        captureQueue.async { self.session.startRunning() }

        // The session dies when the phone is unplugged or interrupted: drop it, the next request starts a new one.
        let center = NotificationCenter.default
        for name in [AVCaptureSession.runtimeErrorNotification, AVCaptureSession.wasInterruptedNotification] {
            observers.append(center.addObserver(forName: name, object: session, queue: nil) { [weak self] _ in
                self?.queue.async { self?.stop() }
            })
        }
        observers.append(center.addObserver(forName: AVCaptureDevice.wasDisconnectedNotification, object: device, queue: nil) { [weak self] _ in
            self?.queue.async { self?.stop() }
        })

        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + 2, repeating: 2)
        timer.setEventHandler { [weak self] in
            guard let self else { return }
            let now = Date()
            if self.viewers.isEmpty && now.timeIntervalSince(self.lastUse) > 10 { return self.stop() }  // nobody watching
            if now.timeIntervalSince(self.startedAt) > 6 && now.timeIntervalSince(self.lastFrameAt) > 4 { self.stop() }  // stalled
        }
        timer.resume()
        watchdog = timer
    }

    func touch() { lastUse = Date() }

    func add(_ conn: NWConnection) {  // on the bridge queue
        let key = ObjectIdentifier(conn)
        viewers[key] = (conn, false)
        touch()
        conn.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed, .cancelled: self?.viewers[key] = nil
            default: break
            }
        }
    }

    private func stop() {  // on the bridge queue
        guard !stopped else { return }
        stopped = true
        observers.forEach { NotificationCenter.default.removeObserver($0) }
        observers.removeAll()
        watchdog?.cancel()
        watchdog = nil
        viewers.values.forEach { $0.conn.cancel() }
        viewers.removeAll()
        captureQueue.async { self.session.stopRunning() }
        onStop(self)
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let pixels = CMSampleBufferGetImageBuffer(sampleBuffer),
              let space = CGColorSpace(name: CGColorSpace.sRGB),
              let jpeg = encoder.jpegRepresentation(
                  of: CIImage(cvPixelBuffer: pixels), colorSpace: space,
                  options: [CIImageRepresentationOption(rawValue: kCGImageDestinationLossyCompressionQuality as String): 0.8])
        else { return }
        queue.async {
            self.lastFrameAt = Date()
            self.publish(jpeg)
        }
    }

    private func publish(_ jpeg: Data) {  // on the bridge queue
        latest = jpeg
        guard !viewers.isEmpty else { return }
        touch()
        var part = Data("--frame\r\nContent-Type: image/jpeg\r\nContent-Length: \(jpeg.count)\r\n\r\n".utf8)
        part.append(jpeg)
        part.append(Data("\r\n".utf8))
        for (key, viewer) in viewers where !viewer.busy {  // a slow viewer skips frames instead of lagging
            viewers[key]?.busy = true
            viewer.conn.send(content: part, completion: .contentProcessed { [weak self] error in
                if error != nil {
                    self?.viewers[key] = nil
                    viewer.conn.cancel()
                } else {
                    self?.viewers[key]?.busy = false
                }
            })
        }
    }
}
