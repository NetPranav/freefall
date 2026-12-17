import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

@Suite struct WindowTilerTests {
    @Test func splitFramesComputeFlushLeftAndRightHalves() {
        let vf = CGRect(x: 0, y: 0, width: 1408, height: 851)
        let frames = SplitFrames.compute(visibleFrame: vf, primaryScreenHeight: 881)
        #expect(frames.left == CGRect(x: 0, y: 30, width: 704, height: 851))
        #expect(frames.right == CGRect(x: 704, y: 30, width: 704, height: 851))
        #expect(frames.left.maxX == frames.right.minX)
        #expect(frames.isInRightHalf(CGPoint(x: 704, y: 400)))
        #expect(!frames.isInRightHalf(CGPoint(x: 703, y: 400)))

        let odd = SplitFrames.compute(visibleFrame: CGRect(x: 10, y: 0, width: 1409, height: 800), primaryScreenHeight: 830)
        #expect(odd.left.width == 704)
        #expect(odd.right.width == 705)
        #expect(odd.left.width + odd.right.width == 1409)
        #expect(odd.left.maxX == odd.right.minX)
    }

    @Test func splitScreenOpenDoesNotStealFocusAndRoutesRightHalfViaBackground() {
        let ex = Executor(mode: .drive)
        ex.splitScreenWorkspace = true
        ex.resolveOpen = { name in
            name.lowercased() == "photo booth" ? .app(path: "/System/Applications/Photo Booth.app") : nil
        }
        var openCalls: [(OpenTarget, Bool)] = []
        ex.performOpen = { target, activate in
            openCalls.append((target, activate))
            return nil
        }
        ex.runningPID = { path in
            path == "/System/Applications/Photo Booth.app" ? 9191 : nil
        }
        var tiledPIDs: [pid_t] = []
        ex.tileSplitOpen = { pid, _ in
            tiledPIDs.append(pid)
        }
        ex.isRightHalfPoint = { $0.x >= 704 }

        let openOutcome = ex.execute(.open(target: "Photo Booth"), mapping: nil)
        #expect(openOutcome.ok)
        #expect(openCalls.count == 1)
        #expect(openCalls[0].1 == false)
        #expect(tiledPIDs == [9191])
        #expect(ex.rightWorkspacePID == 9191)
        #expect(ex.lastPID == 9191)

        // Clicking a point in the right half uses background (never HID cgevent on the user's cursor).
        let display = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1408, heightPt: 851, scale: 1)
        let mapping = Mapping(shotW: 1408, shotH: 851, display: display)
        let rightClick = ex.execute(.click(x: 900, y: 400, button: .left, count: 1), mapping: mapping)
        #expect(rightClick.via != "hid-events")
    }

    @Test func splitScreenSessionConfigDoesNotInterruptOnUserTyping() {
        var cfg = SessionConfig()
        cfg.mode = .drive
        #expect(cfg.interruptsOnInput)
        cfg.splitScreenWorkspace = true
        #expect(!cfg.interruptsOnInput)
    }
}
