import Foundation
import Testing
@testable import agtermCore

@MainActor
struct PortableAdapterTests {
    @Test func maximumFontPickerFitsTheMinimumLinuxWindow() {
        let metrics = InterfaceMetrics(fontSize: 20)
        let width = metrics.fittedPanelWidth(idealAtDefault: 320, windowWidth: 480, terminalAreaInset: 0)
        #expect(width == 480 - 2 * InterfaceMetrics.panelMargin)
        #expect(width < metrics.scaled(320))
        let switcher = metrics.fittedPanelWidth(idealAtDefault: 460, windowWidth: 480, terminalAreaInset: 0)
        #expect(switcher == 480 - 2 * InterfaceMetrics.panelMargin)
        #expect(switcher < metrics.scaled(460))
    }

    @Test func paneFocusModePreservesRolesAndPhysicalPositions() {
        #expect(ControlPaneFocusMode.parse("left") == .left)
        #expect(ControlPaneFocusMode.parse("top") == .top)
        #expect(ControlPaneFocusMode.parse("primary") == .primary)
        #expect(ControlPaneFocusMode.parse("right") == .right)
        #expect(ControlPaneFocusMode.parse("bottom") == .bottom)
        #expect(ControlPaneFocusMode.parse("split") == .split)
        #expect(ControlPaneFocusMode.parse("other") == .toggle)
        #expect(ControlPaneFocusMode.parse("toggle") == .toggle)
    }
    @Test func splitResizeTargetPreservesSelectorsAndConvertsForBothSlotOrders() {
        #expect(ControlSplitResizeTarget.parse("primary") == .primary)
        #expect(ControlSplitResizeTarget.parse("split") == .split)
        #expect(ControlSplitResizeTarget.parse("left") == .left)
        #expect(ControlSplitResizeTarget.parse("right") == .right)
        #expect(ControlSplitResizeTarget.parse("top") == .top)
        #expect(ControlSplitResizeTarget.parse("bottom") == .bottom)
        #expect(ControlSplitResizeTarget.parse("other") == nil)

        #expect(ControlSplitResizeTarget.primary.primaryRatioDelta(0.1, primaryInEndSlot: true) == 0.1)
        #expect(ControlSplitResizeTarget.split.primaryRatioDelta(0.1, primaryInEndSlot: false) == -0.1)
        for target in [ControlSplitResizeTarget.left, .top] {
            #expect(target.primaryRatioDelta(0.1, primaryInEndSlot: false) == 0.1)
            #expect(target.primaryRatioDelta(0.1, primaryInEndSlot: true) == -0.1)
        }
        for target in [ControlSplitResizeTarget.right, .bottom] {
            #expect(target.primaryRatioDelta(0.1, primaryInEndSlot: false) == -0.1)
            #expect(target.primaryRatioDelta(0.1, primaryInEndSlot: true) == 0.1)
        }
    }

    @Test func scheduleRoutesThroughInjectedTimerSeam() throws {
        // The GTK port replaces MainTimer's dispatch-main-queue default (never drained under a GLib main
        // loop) with a g_timeout_add timer; drive a fake timer to prove the Debouncer's schedule /
        // reschedule / fire route through that shared seam.
        try withFakeMainTimer { timers in
            let debouncer = Debouncer()
            var ran = 0
            debouncer.schedule(after: 5) { ran += 1 }
            #expect(timers.delays == [5])
            debouncer.schedule(after: 7) { ran += 10 } // reschedule cancels the first pending timer
            #expect(timers.cancelled == [0])
            timers.fire(try #require(timers.index(ofDelay: 7))) // the injected timer fires -> latest action only
            #expect(ran == 10)
        }
    }
    @Test func cancelAndFlushStopTheInjectedTimer() {
        withFakeMainTimer { timers in
            let debouncer = Debouncer()
            var ran = 0
            debouncer.schedule(after: 1) { ran += 1 }
            debouncer.cancel()
            #expect(timers.cancelled == [0])
            timers.fireEvenIfCancelled(0) // a stale fire after cancel finds no action — must be a no-op
            #expect(ran == 0)
            debouncer.schedule(after: 1) { ran += 10 }
            debouncer.flush() // flush cancels the timer and runs the action synchronously
            #expect(timers.cancelled == [0, 1])
            #expect(ran == 10)
            timers.fireEvenIfCancelled(1) // stale fire after flush: action already consumed
            #expect(ran == 10)
        }
    }

}
