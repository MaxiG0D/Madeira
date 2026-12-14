// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// The in-game menu of the couch interface: a panel from the right over the running
// game (Home, or Back and Start together, opens and closes it, as the Session menu).
// The frame rate on top, the switches used mid-game as tiles, then the per-game
// choices as rows and the session's actions. It sets what the Session menu sets,
// on the same model, so the game's profile keeps it.

import Combine
import SwiftUI

struct CouchQuickMenu: View {
    @ObservedObject private var model = LibraryModel.shared
    @ObservedObject private var controls = TouchControlsModel.shared
    @ObservedObject private var focus = CouchFocus.shared
    @State private var eco = madeira_get_eco() != 0
    @State private var shown = false
    @State private var samples: [Double] = []
    @State private var lastCount: UInt64 = 0
    @State private var lastTime = Date()
    private let ticks = Timer.publish(every: 0.5, on: .main, in: .common).autoconnect()
    private let sessionTools = MadeiraConfig.flag("MADEIRA_SESSION_TOOLS")
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .trailing) {
                Color.black.opacity(shown ? 0.45 : 0)
                    .ignoresSafeArea()
                    .onTapGesture { close() }
                panel
                    .frame(width: min(440, geo.size.width - 40))
                    .frame(maxHeight: .infinity)
                    .background(Color(couch: 0x11151C).ignoresSafeArea())
                    .shadow(color: .black.opacity(0.5), radius: 40, x: -12)
                    .offset(x: shown ? 0 : 480)
            }
        }
        .foregroundStyle(Couch.text)
        .preferredColorScheme(.dark)
        .background(CouchTouchSpy().frame(width: 0, height: 0))
        .couchScope("quick", hints: [CouchHint(button: .a, title: "Select"), CouchHint(button: .b, title: "Resume")], handlers: handlers)
        .onAppear {
            focus.retain()
            focus.suspended = false
            eco = madeira_get_eco() != 0
            lastCount = madeira_shown_frame_count(); lastTime = Date()
            withAnimation(reduceMotion ? .easeOut(duration: 0.15) : .spring(response: 0.38, dampingFraction: 0.88)) { shown = true }
        }
        .onDisappear { focus.release() }
        .onReceive(ticks) { now in
            let count = madeira_shown_frame_count()
            let frames = count >= lastCount ? count - lastCount : 0
            let rate = Double(frames) / max(0.001, now.timeIntervalSince(lastTime))
            lastCount = count; lastTime = now
            samples.append(rate)
            if samples.count > 40 { samples.removeFirst(samples.count - 40) }
        }
    }

    private var handlers: CouchHandlers {
        CouchHandlers(buttons: [.b: close], initialFocus: { "quick.resume" })
    }

    private func close() { model.menu = false }

    private var panel: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .firstTextBaseline) {
                Text(model.activeEntry?.title ?? "")
                    .font(Couch.title(22)).lineLimit(1)
                Spacer()
                TimelineView(.everyMinute) { context in
                    Text(context.date, format: .dateTime.hour().minute())
                        .font(Couch.body(15, .semibold)).monospacedDigit().foregroundStyle(Couch.secondary)
                }
            }
            frameRate
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                CouchTile(title: "Touch controls", symbol: "hand.tap", on: controls.visible)
                    .couchFocusable("quick.touch") { controls.visible.toggle(); model.saveCurrentProfile() }
                CouchTile(title: "Keyboard", symbol: "keyboard", on: false)
                    .couchFocusable("quick.keyboard") { model.menu = false; LibraryKeyboard.show() }
                CouchTile(title: "Eco", symbol: "leaf", on: eco)
                    .couchFocusable("quick.eco") { eco.toggle(); madeira_set_eco(eco ? 1 : 0) }
                CouchTile(title: "Overlay", symbol: "speedometer", on: model.performance)
                    .couchFocusable("quick.overlay") { model.performance.toggle(); model.saveCurrentProfile() }
            }
            VStack(spacing: 8) {
                ForEach(rows) { row in
                    CouchSettingRow(row: row)
                        .couchFocusable("quick.row." + row.id, activate: { row.change(1) }, adjust: row.change)
                }
            }
            Spacer(minLength: 0)
            VStack(spacing: 8) {
                CouchMenuButton(title: "Resume").couchFocusable("quick.resume", activate: close)
                CouchMenuButton(title: "Edit controls").couchFocusable("quick.edit") {
                    controls.visible = true; controls.editing = true; model.menu = false
                }
                if model.dockGameEnded {
                    CouchMenuButton(title: "Close Madeira").couchFocusable("quick.closeapp") {
                        LogStore.shared.log("[frontend] closing Madeira after the Dock game ended")
                        exit(0)
                    }
                } else if model.forceCloseOffered {
                    CouchMenuButton(title: "Force close Madeira", danger: true).couchFocusable("quick.force") {
                        LogStore.shared.log("[frontend] force close: the program ignored the close request; closing Madeira", level: .error)
                        exit(0)
                    }
                } else {
                    CouchMenuButton(title: "Quit game", danger: true).couchFocusable("quick.quit") { model.requestQuit() }
                }
            }
            CouchHintBar().padding(.horizontal, -Couch.margin)
        }
        .padding(.horizontal, 26)
        .padding(.top, 26)
    }

    private var frameRate: some View {
        let rate = samples.last ?? 0
        return HStack(spacing: 14) {
            Text(String(format: "%.0f", rate))
                .font(Couch.title(32)).monospacedDigit()
                .foregroundStyle(rate >= 45 || rate == 0 ? Couch.good : rate >= 25 ? Couch.accent : Couch.danger)
                .contentTransition(.numericText())
                .animation(.snappy(duration: 0.25), value: Int(rate))
            Text("fps").font(Couch.body(15, .semibold)).foregroundStyle(Couch.secondary)
            Spacer()
            CouchSparkline(values: samples).frame(width: 190, height: 34)
        }
        .padding(.horizontal, 18)
        .frame(height: 68)
        .background(RoundedRectangle(cornerRadius: Couch.radius, style: .continuous).fill(Couch.raised))
    }

    private var rows: [CouchSetting] {
        var list: [CouchSetting] = []
        var fps: [(Int, String)] = []
        if ProMotionIntent.has30Cap || model.fpsMode == 3 { fps.append((3, "30")) }
        if ProMotionIntent.has40Cap || model.fpsMode == 4 { fps.append((4, "40")) }
        fps += [(1, "60"), (0, "Display maximum"), (2, "Uncapped")]
        list.append(.choice("fps", "Frame limit", fps, model.fpsMode) { model.setFPS($0) })
        if GamepadInput.keyboardMouseAvailable {
            list.append(.choice("pad", "Controller", [("", "Game's own"), ("dinput", "XInput and DirectInput"), ("keys", "Keyboard and mouse")],
                                model.controllerMode ?? "") { mode in
                model.controllerMode = mode.isEmpty ? nil : mode; model.saveCurrentProfile()
            })
        }
        if sessionTools {
            list.append(.choice("scaling", "Scaling", DisplayMode.allCases.map { ($0, $0.label) }, model.displayMode) { model.displayMode = $0 })
        }
        return list
    }
}

/// A switch as a tile: its symbol and name, amber when on.
struct CouchTile: View {
    let title: String
    let symbol: String
    let on: Bool
    @Environment(\.couchFocused) private var focused

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: symbol).font(.system(size: 17, weight: .semibold))
            Text(title).font(Couch.body(15, .semibold)).lineLimit(1).minimumScaleFactor(0.8)
            Spacer(minLength: 0)
            Circle().fill(on ? Couch.accent : Couch.line).frame(width: 9, height: 9)
        }
        .foregroundStyle(focused ? Couch.ground : Couch.text)
        .padding(.horizontal, 16)
        .frame(height: 60)
        .background {
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(focused ? Couch.text : (on ? Color(couch: 0x2A2416) : Couch.raised))
        }
        .overlay {
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(Couch.accent, lineWidth: 2).opacity(on && !focused ? 1 : 0)
        }
        .scaleEffect(focused ? 1.03 : 1)
        .animation(Couch.focusSpring, value: focused)
        .animation(.easeInOut(duration: 0.2), value: on)
    }
}

/// One of the session's actions at the panel's foot.
struct CouchMenuButton: View {
    let title: String
    var danger = false
    @Environment(\.couchFocused) private var focused

    var body: some View {
        Text(title)
            .font(Couch.body(17, focused ? .bold : .semibold))
            .foregroundStyle(focused ? Couch.ground : (danger ? Couch.danger : Couch.text))
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 20)
            .frame(height: 54)
            .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(focused ? Couch.text : Couch.raised))
            .scaleEffect(focused ? 1.015 : 1)
            .animation(Couch.focusSpring, value: focused)
    }
}

/// The last seconds of frame rate as a line.
struct CouchSparkline: View {
    let values: [Double]
    var body: some View {
        Canvas { context, size in
            guard values.count > 1 else { return }
            let top = max(60, values.max() ?? 60)
            var path = Path()
            for (i, v) in values.enumerated() {
                let x = size.width * CGFloat(i) / CGFloat(max(1, values.count - 1))
                let y = size.height * (1 - CGFloat(min(v, top) / top))
                if i == 0 { path.move(to: CGPoint(x: x, y: y)) } else { path.addLine(to: CGPoint(x: x, y: y)) }
            }
            context.stroke(path, with: .color(Couch.good), style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
        }
    }
}
