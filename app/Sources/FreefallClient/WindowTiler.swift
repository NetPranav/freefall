import AppKit
import ApplicationServices
import CoreGraphics
import Foundation

/// Left/right 50% display frames in Quartz/AX top-left global points.
public struct SplitFrames: Equatable, Sendable {
    public let left: CGRect
    public let right: CGRect
    public let splitX: CGFloat

    public init(left: CGRect, right: CGRect) {
        self.left = left
        self.right = right
        self.splitX = right.minX
    }

    /// Compute left/right 50% frames from AppKit `visibleFrame` and the primary screen height.
    public static func compute(visibleFrame vf: CGRect, primaryScreenHeight: CGFloat) -> SplitFrames {
        let topY = primaryScreenHeight - (vf.origin.y + vf.size.height)
        let leftW = floor(vf.size.width / 2.0)
        let rightW = vf.size.width - leftW
        let left = CGRect(x: vf.origin.x, y: topY, width: leftW, height: vf.size.height)
        let right = CGRect(x: vf.origin.x + leftW, y: topY, width: rightW, height: vf.size.height)
        return SplitFrames(left: left, right: right)
    }

    public func isInRightHalf(_ point: CGPoint) -> Bool {
        point.x >= splitX
    }
}

/// Tiles macOS application windows into left/right 50% split-screen halves via Accessibility.
public enum WindowTiler {
    public enum Side: Sendable {
        case left
        case right
    }

    private static let fallbackVisibleFrame = CGRect(x: 0, y: 0, width: 1408, height: 851)
    private static let fallbackPrimaryHeight: CGFloat = 876

    public static func currentSplitFrames(forWindowOrigin origin: CGPoint? = nil) -> SplitFrames {
        let screens = NSScreen.screens
        guard let primary = screens.first else {
            return SplitFrames.compute(visibleFrame: fallbackVisibleFrame, primaryScreenHeight: fallbackPrimaryHeight)
        }
        let primaryHeight = primary.frame.height
        var chosen: NSScreen?
        if let origin {
            let appKitY = primaryHeight - origin.y
            let pt = NSPoint(x: origin.x, y: appKitY)
            chosen = screens.first { $0.frame.contains(pt) }
        }
        let screen = chosen ?? NSScreen.main ?? primary
        return SplitFrames.compute(visibleFrame: screen.visibleFrame, primaryScreenHeight: primaryHeight)
    }

    public static func isInRightHalf(_ point: CGPoint) -> Bool {
        currentSplitFrames(forWindowOrigin: point).isInRightHalf(point)
    }

    private static func targetWindow(for pid: pid_t) -> AXUIElement? {
        let axApp = AXUIElementCreateApplication(pid)
        for attr in [kAXFocusedWindowAttribute, kAXMainWindowAttribute] {
            var raw: CFTypeRef?
            if AXUIElementCopyAttributeValue(axApp, attr as CFString, &raw) == .success, let raw {
                return (raw as! AXUIElement)
            }
        }
        var rawList: CFTypeRef?
        guard AXUIElementCopyAttributeValue(axApp, kAXWindowsAttribute as CFString, &rawList) == .success,
              let windows = rawList as? [AXUIElement], !windows.isEmpty else {
            return nil
        }
        for win in windows {
            var minRef: CFTypeRef?
            let minimized = AXUIElementCopyAttributeValue(win, kAXMinimizedAttribute as CFString, &minRef) == .success
                && (minRef as? Bool == true)
            if !minimized {
                return win
            }
        }
        return windows.first
    }

    private static func windowOrigin(_ win: AXUIElement) -> CGPoint? {
        var raw: CFTypeRef?
        guard AXUIElementCopyAttributeValue(win, kAXPositionAttribute as CFString, &raw) == .success,
              let raw, CFGetTypeID(raw) == AXValueGetTypeID() else {
            return nil
        }
        var pt = CGPoint.zero
        return AXValueGetValue(raw as! AXValue, .cgPoint, &pt) ? pt : nil
    }

    @discardableResult
    private static func setWindowFrame(_ win: AXUIElement, rect: CGRect) -> Bool {
        var fsRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(win, "AXFullScreen" as CFString, &fsRef) == .success,
           (fsRef as? Bool) == true {
            return false
        }
        var minRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(win, kAXMinimizedAttribute as CFString, &minRef) == .success,
           (minRef as? Bool) == true {
            AXUIElementSetAttributeValue(win, kAXMinimizedAttribute as CFString, kCFBooleanFalse)
        }
        var pos = rect.origin
        var size = rect.size
        guard let posVal = AXValueCreate(.cgPoint, &pos),
              let sizeVal = AXValueCreate(.cgSize, &size) else {
            return false
        }
        // Set size -> position -> size so macOS does not clamp width against the opposite screen edge.
        let r1 = AXUIElementSetAttributeValue(win, kAXSizeAttribute as CFString, sizeVal)
        let r2 = AXUIElementSetAttributeValue(win, kAXPositionAttribute as CFString, posVal)
        let r3 = AXUIElementSetAttributeValue(win, kAXSizeAttribute as CFString, sizeVal)
        return r2 == .success && (r1 == .success || r3 == .success)
    }

    @discardableResult
    public static func tile(pid: pid_t, side: Side, waitSeconds: Double = 0, raise: Bool = false) -> Bool {
        let deadline = Date().addingTimeInterval(max(0, waitSeconds))
        var win: AXUIElement?
        while true {
            if let found = targetWindow(for: pid) {
                win = found
                break
            }
            if Date() >= deadline { break }
            usleep(120_000)
        }
        guard let win else { return false }
        let frames = currentSplitFrames(forWindowOrigin: windowOrigin(win))
        let targetRect = side == .left ? frames.left : frames.right
        let ok = setWindowFrame(win, rect: targetRect)
        if raise {
            AXUIElementPerformAction(win, kAXRaiseAction as CFString)
        }
        return ok
    }

    @discardableResult
    public static func tileFrontmostWorkAppLeft(
        excludingPIDs: Set<pid_t> = [],
        excludingBundleIDs: Set<String> = ["ai.freefall.app"]
    ) -> pid_t? {
        guard let app = NSWorkspace.shared.frontmostApplication,
              app.activationPolicy == .regular else {
            return nil
        }
        let pid = app.processIdentifier
        if excludingPIDs.contains(pid) { return nil }
        if let bid = app.bundleIdentifier, excludingBundleIDs.contains(bid) { return nil }
        _ = tile(pid: pid, side: .left, waitSeconds: 0, raise: false)
        return pid
    }

    public static func restoreFocus(pid: pid_t) {
        guard let app = NSRunningApplication(processIdentifier: pid), !app.isTerminated else {
            return
        }
        app.activate()
    }
}
