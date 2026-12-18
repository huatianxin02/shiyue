import AppKit
import CoreImage

// Only the local APK installer URL is encoded. Pairing stays in the settings window.
guard CommandLine.arguments.count == 2,
      let filter = CIFilter(name: "CIQRCodeGenerator") else { exit(1) }
filter.setValue(Data(CommandLine.arguments[1].utf8), forKey: "inputMessage")
filter.setValue("M", forKey: "inputCorrectionLevel")
guard let image = filter.outputImage else { exit(1) }
let background = CIImage(color: .white).cropped(to: image.extent.insetBy(dx: -4, dy: -4))
let scaled = image.composited(over: background).transformed(by: CGAffineTransform(scaleX: 10, y: 10))
guard let qr = CIContext().createCGImage(scaled, from: scaled.extent),
      let png = NSBitmapImageRep(cgImage: qr).representation(using: .png, properties: [:]) else { exit(1) }
FileHandle.standardOutput.write(png)
