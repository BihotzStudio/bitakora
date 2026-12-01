// bitakora-audiotap: everything the Mac plays (except Bitakora itself), for the backend's "them" track.
//
// Output on stdout: a 4-byte little-endian UInt32 with the sample rate, then float32 little-endian mono samples.
// It exits when stdin closes (the backend quit or stopped the recording) and on SIGTERM. Errors go to stderr,
// in Spanish: the backend copies them to backend.log.
//
// Uses ScreenCaptureKit (macOS 13+). macOS asks once for the "Grabación de pantalla y audio del sistema"
// permission, for Bitakora (the app that started this helper). Build: build.sh.
import CoreAudio
import CoreMedia
import Foundation
import ScreenCaptureKit

func fail(_ message: String, _ code: Int32) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(code)
}

/// Writes everything to stdout; a closed pipe (the backend is gone) ends the helper.
func writeAll(_ data: Data) {
    data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
        guard let base = raw.baseAddress else { return }
        var offset = 0
        while offset < raw.count {
            let n = write(STDOUT_FILENO, base + offset, raw.count - offset)
            if n < 0 && errno == EINTR { continue }
            if n <= 0 { exit(0) }
            offset += n
        }
    }
}

final class Tap: NSObject, SCStreamOutput, SCStreamDelegate {
    var capture: SCStream?
    private var wroteHeader = false

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, CMSampleBufferIsValid(sampleBuffer),
              let format = CMSampleBufferGetFormatDescription(sampleBuffer),
              let asbdPointer = CMAudioFormatDescriptionGetStreamBasicDescription(format) else { return }
        let asbd = asbdPointer.pointee
        guard asbd.mFormatID == kAudioFormatLinearPCM, asbd.mFormatFlags & kAudioFormatFlagIsFloat != 0,
              asbd.mBitsPerChannel == 32 else { return }
        let frames = CMSampleBufferGetNumSamples(sampleBuffer)
        guard frames > 0 else { return }

        var listSize = 0
        CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer, bufferListSizeNeededOut: &listSize, bufferListOut: nil, bufferListSize: 0,
            blockBufferAllocator: nil, blockBufferMemoryAllocator: nil, flags: 0, blockBufferOut: nil)
        guard listSize > 0 else { return }
        let listMemory = UnsafeMutableRawPointer.allocate(byteCount: listSize, alignment: 16)
        defer { listMemory.deallocate() }
        let list = listMemory.bindMemory(to: AudioBufferList.self, capacity: 1)
        var block: CMBlockBuffer?
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer, bufferListSizeNeededOut: nil, bufferListOut: list, bufferListSize: listSize,
            blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment, blockBufferOut: &block)
        guard status == noErr else { return }

        // Downmix to mono: one buffer per channel (non-interleaved, what ScreenCaptureKit sends) or interleaved.
        var mono = [Float](repeating: 0, count: frames)
        let buffers = UnsafeMutableAudioBufferListPointer(list)
        let channels = max(Int(asbd.mChannelsPerFrame), 1)
        if asbd.mFormatFlags & kAudioFormatFlagIsNonInterleaved != 0 {
            var used = 0
            for buffer in buffers {
                guard let data = buffer.mData else { continue }
                let samples = data.assumingMemoryBound(to: Float.self)
                for i in 0..<min(frames, Int(buffer.mDataByteSize) / 4) { mono[i] += samples[i] }
                used += 1
            }
            if used > 1 { for i in 0..<frames { mono[i] /= Float(used) } }
        } else if let first = buffers.first, let data = first.mData {
            let samples = data.assumingMemoryBound(to: Float.self)
            for i in 0..<min(frames, Int(first.mDataByteSize) / 4 / channels) {
                var sum: Float = 0
                for c in 0..<channels { sum += samples[i * channels + c] }
                mono[i] = sum / Float(channels)
            }
        }

        var out = Data(capacity: frames * 4 + 4)
        if !wroteHeader {
            var rate = UInt32(asbd.mSampleRate).littleEndian
            withUnsafeBytes(of: &rate) { out.append(contentsOf: $0) }
            wroteHeader = true
        }
        mono.withUnsafeBufferPointer { out.append($0) }
        writeAll(out)
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fail("La captura del audio del sistema se ha detenido: \(error.localizedDescription)", 3)
    }
}

signal(SIGPIPE, SIG_IGN)  // a closed pipe makes write() fail instead of killing the helper mid-buffer
// The backend keeps stdin open while it wants audio: EOF means stop.
Thread.detachNewThread {
    var byte: UInt8 = 0
    while read(STDIN_FILENO, &byte, 1) > 0 {}
    exit(0)
}

let tap = Tap()
let audioQueue = DispatchQueue(label: "bitakora.audiotap.audio")
let videoQueue = DispatchQueue(label: "bitakora.audiotap.video")

SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: true) { content, error in
    guard let content = content, let display = content.displays.first else {
        fail("Sin permiso de «Grabación de pantalla y audio del sistema» para Bitakora (Ajustes del Sistema > "
             + "Privacidad y seguridad): solo se transcribe el micrófono. \(error?.localizedDescription ?? "")", 2)
    }
    // Bitakora's own sounds are not part of the meeting.
    let own = content.applications.filter { $0.bundleIdentifier == "com.bitakora.app" }
    let filter = SCContentFilter(display: display, excludingApplications: own, exceptingWindows: [])
    let config = SCStreamConfiguration()
    config.capturesAudio = true
    config.excludesCurrentProcessAudio = true
    config.sampleRate = 48000
    config.channelCount = 2
    // ScreenCaptureKit always captures video too: the smallest frame, once a second, and it is dropped.
    config.width = 2
    config.height = 2
    config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
    config.showsCursor = false

    let stream = SCStream(filter: filter, configuration: config, delegate: tap)
    do {
        try stream.addStreamOutput(tap, type: .audio, sampleHandlerQueue: audioQueue)
        try stream.addStreamOutput(tap, type: .screen, sampleHandlerQueue: videoQueue)
    } catch {
        fail("No se pudo preparar la captura del audio del sistema: \(error.localizedDescription)", 3)
    }
    tap.capture = stream
    stream.startCapture { error in
        if let error = error {
            fail("No se pudo empezar a capturar el audio del sistema: \(error.localizedDescription)", 3)
        }
    }
}

dispatchMain()
