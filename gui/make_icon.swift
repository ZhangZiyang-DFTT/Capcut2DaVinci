import AppKit
import Foundation

let outDir = CommandLine.arguments[1]
let fm = FileManager.default
try fm.createDirectory(atPath: outDir, withIntermediateDirectories: true)

let sizes: [(Int, String)] = [
    (16, "icon_16x16.png"),
    (32, "icon_16x16@2x.png"),
    (32, "icon_32x32.png"),
    (64, "icon_32x32@2x.png"),
    (128, "icon_128x128.png"),
    (256, "icon_128x128@2x.png"),
    (256, "icon_256x256.png"),
    (512, "icon_256x256@2x.png"),
    (512, "icon_512x512.png"),
    (1024, "icon_512x512@2x.png"),
]

for (px, name) in sizes {
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: px,
        pixelsHigh: px,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)

    let s = CGFloat(px)
    let margin = s * 0.08
    let rect = NSRect(x: margin, y: margin, width: s - 2 * margin, height: s - 2 * margin)
    let corner = (s - 2 * margin) * 0.225
    let path = NSBezierPath(roundedRect: rect, xRadius: corner, yRadius: corner)

    // macOS dark slate-blue gradient background
    let grad = NSGradient(colors: [
        NSColor(calibratedRed: 0.11, green: 0.16, blue: 0.28, alpha: 1.0),
        NSColor(calibratedRed: 0.05, green: 0.34, blue: 0.62, alpha: 1.0),
    ])!
    grad.draw(in: path, angle: -65)

    // Subtle inner highlight border
    NSColor.white.withAlphaComponent(0.18).setStroke()
    path.lineWidth = max(1.0, s * 0.012)
    path.stroke()

    // Stylized timeline tracks (V2, V1, A1)
    let trackX = margin + (s - 2 * margin) * 0.16
    let trackW = (s - 2 * margin) * 0.68
    let barH = s * 0.095
    let r = barH * 0.42

    // V2 clip (accent orange/gold)
    let v2 = NSBezierPath(roundedRect: NSRect(x: trackX + trackW * 0.22, y: s * 0.58, width: trackW * 0.52, height: barH), xRadius: r, yRadius: r)
    NSColor(calibratedRed: 1.0, green: 0.62, blue: 0.24, alpha: 0.95).setFill()
    v2.fill()

    // V1 clips (bright sky blue)
    let v1a = NSBezierPath(roundedRect: NSRect(x: trackX, y: s * 0.43, width: trackW * 0.55, height: barH), xRadius: r, yRadius: r)
    NSColor(calibratedRed: 0.32, green: 0.74, blue: 1.0, alpha: 0.96).setFill()
    v1a.fill()

    let v1b = NSBezierPath(roundedRect: NSRect(x: trackX + trackW * 0.59, y: s * 0.43, width: trackW * 0.41, height: barH), xRadius: r, yRadius: r)
    NSColor(calibratedRed: 0.52, green: 0.84, blue: 1.0, alpha: 0.96).setFill()
    v1b.fill()

    // A1 audio clip (mint teal)
    let a1 = NSBezierPath(roundedRect: NSRect(x: trackX, y: s * 0.28, width: trackW * 0.82, height: barH * 0.85), xRadius: r, yRadius: r)
    NSColor(calibratedRed: 0.20, green: 0.84, blue: 0.72, alpha: 0.92).setFill()
    a1.fill()

    NSGraphicsContext.restoreGraphicsState()

    let pngData = rep.representation(using: .png, properties: [:])!
    try pngData.write(to: URL(fileURLWithPath: "\(outDir)/\(name)"))
}
