import AppKit

func color(_ rgb: UInt32, _ opacity: CGFloat = 1) -> CGColor {
    CGColor(
        red: CGFloat((rgb >> 16) & 255) / 255,
        green: CGFloat((rgb >> 8) & 255) / 255,
        blue: CGFloat(rgb & 255) / 255,
        alpha: opacity
    )
}

let space = CGColorSpace(name: CGColorSpace.sRGB)!

func gradient(_ colors: [CGColor]) -> CGGradient {
    CGGradient(colorsSpace: space, colors: colors as CFArray, locations: nil)!
}

func icon(at pixels: Int) -> NSBitmapImageRep {
    let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8,
        samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
        bytesPerRow: 0, bitsPerPixel: 0
    )!
    let graphics = NSGraphicsContext(bitmapImageRep: bitmap)!
    let ctx = graphics.cgContext
    ctx.clear(CGRect(x: 0, y: 0, width: pixels, height: pixels))
    let scale = CGFloat(pixels) / 1024
    ctx.scaleBy(x: scale, y: scale)

    func rounded(_ rect: CGRect, _ radius: CGFloat) -> CGPath {
        CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
    }

    func fill(_ path: CGPath, _ paint: CGColor) {
        ctx.addPath(path)
        ctx.setFillColor(paint)
        ctx.fillPath()
    }

    func trace(_ path: CGPath, _ paint: CGColor, _ width: CGFloat) {
        ctx.addPath(path)
        ctx.setStrokeColor(paint)
        ctx.setLineWidth(width)
        ctx.strokePath()
    }

    func blend(_ path: CGPath, _ colors: [CGColor], from start: CGPoint, to end: CGPoint) {
        ctx.saveGState()
        ctx.addPath(path)
        ctx.clip()
        ctx.drawLinearGradient(gradient(colors), start: start, end: end, options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
        ctx.restoreGState()
    }

    let tile = rounded(CGRect(x: 70, y: 70, width: 884, height: 884), 192)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -16), blur: 30, color: color(0x000000, 0.48))
    fill(tile, color(0x19242f))
    ctx.restoreGState()
    blend(tile, [color(0x344b56), color(0x17242f), color(0x0c131d)],
          from: CGPoint(x: 340, y: 945), to: CGPoint(x: 600, y: 110))
    trace(tile, color(0xd9ebee, 0.18), 3)

    let orbit = CGMutablePath()
    orbit.move(to: CGPoint(x: 215, y: 671))
    orbit.addQuadCurve(to: CGPoint(x: 789, y: 728), control: CGPoint(x: 514, y: 938))
    trace(orbit, color(0xacc5c7, 0.40), 5)
    for (x, y, radius) in [(247.0, 733.0, 7.0), (415, 816, 6), (730, 794, 8), (787, 728, 13), (586, 866, 4)] {
        fill(CGPath(ellipseIn: CGRect(x: x - radius, y: y - radius, width: 2 * radius, height: 2 * radius),
                    transform: nil), color(0xf2d9ab, 0.84))
    }

    // The pier and bridge are simplified from the planner's telescope mark.
    let pier = rounded(CGRect(x: 463, y: 264, width: 98, height: 414), 29)
    blend(pier, [color(0x5c747a), color(0x253842)],
          from: CGPoint(x: 512, y: 677), to: CGPoint(x: 512, y: 265))
    let bridge = rounded(CGRect(x: 244, y: 430, width: 536, height: 105), 43)
    blend(bridge, [color(0x758e91), color(0x3d525d)],
          from: CGPoint(x: 512, y: 532), to: CGPoint(x: 512, y: 430))
    let base = rounded(CGRect(x: 276, y: 236, width: 472, height: 62), 25)
    blend(base, [color(0x779392), color(0x40545e)],
          from: CGPoint(x: 512, y: 297), to: CGPoint(x: 512, y: 236))

    for x: CGFloat in [350, 674] {
        let mount = CGPath(ellipseIn: CGRect(x: x - 150, y: 359, width: 300, height: 300), transform: nil)
        ctx.saveGState()
        ctx.setShadow(offset: CGSize(width: 0, height: -12), blur: 18, color: color(0x000000, 0.50))
        fill(mount, color(0x111c27))
        ctx.restoreGState()
        trace(mount, color(0x8da3a4), 6)
        let mirror = CGPath(ellipseIn: CGRect(x: x - 122, y: 387, width: 244, height: 244), transform: nil)
        blend(mirror, [color(0xf9e7bf), color(0xd7ae73), color(0x906641)],
              from: CGPoint(x: x - 65, y: 629), to: CGPoint(x: x + 48, y: 388))
        trace(mirror, color(0xffe8b0, 0.62), 3)
        let reflection = CGMutablePath()
        reflection.move(to: CGPoint(x: x - 79, y: 516))
        reflection.addQuadCurve(to: CGPoint(x: x + 61, y: 571), control: CGPoint(x: x - 24, y: 589))
        ctx.setLineCap(.round)
        trace(reflection, color(0xfff5df, 0.83), 12)
    }
    return bitmap
}

let output = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let suffix = scale == 2 ? "@2x" : ""
        let file = output.appendingPathComponent("icon_\(size)x\(size)\(suffix).png")
        try icon(at: size * scale).representation(using: .png, properties: [:])!.write(to: file)
    }
}
