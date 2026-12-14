// SPDX-License-Identifier: GPL-3.0-or-later
// Madeira Converter Exception: see LICENSE-EXCEPTION.md
//
// The couch interface's foundation: its switch, its look, and the controller focus
// every couch screen is driven by.
//
// FOCUS. Every control a controller can reach is marked .couchFocusable(id:). It
// reports its frame in the window; the D-pad or the left stick moves the focus to the
// nearest control in that direction (a screen can take a move first, as the library
// grid does by rows and columns). A runs the focused control, B, X, Y, the shoulders
// and Menu go to what the active screen assigned. A screen is a SCOPE: only the
// controls of the scope on top of the stack take the focus, and each scope remembers
// where its focus was. The pad is read on a display link while a couch screen is up,
// never while a game has the pad. Touch works as usual and hides the focus ring until
// the pad is used again; that first press only shows the ring.

import SwiftUI
import GameController
import UIKit
import UIKit.UIGestureRecognizerSubclass

// MARK: - Switch

enum CouchUI {
    /// UserDefaults key of Settings › Interface › Couch interface. On by default in this
    /// fork; madeira.cfg env.MADEIRA_COUCH_UI = 0 makes the default off.
    static let key = "madeiraCouchUI"
    static var isOn: Bool {
        if UserDefaults.standard.object(forKey: key) == nil { return MadeiraConfig.flag("MADEIRA_COUCH_UI") }
        return UserDefaults.standard.bool(forKey: key)
    }
    static func set(_ on: Bool) { UserDefaults.standard.set(on, forKey: key) }
}

// MARK: - Look

extension Color {
    init(couch hex: UInt32, opacity: Double = 1) {
        self.init(.sRGB,
                  red: Double((hex >> 16) & 0xFF) / 255,
                  green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255,
                  opacity: opacity)
    }
}

enum Couch {
    static let ground = Color(couch: 0x0B0E13)
    static let surface = Color(couch: 0x151A22)
    static let raised = Color(couch: 0x1E2530)
    static let line = Color(couch: 0x2A323E)
    static let text = Color(couch: 0xF2F4F7)
    static let secondary = Color(couch: 0xC9D1DB)
    static let faint = Color(couch: 0x8A95A5)
    static let accent = Color(couch: 0xFFB547)
    static let onAccent = Color(couch: 0x1A1206)
    static let good = Color(couch: 0x7ED1A0)
    static let danger = Color(couch: 0xFF8A7A)

    static let margin: CGFloat = 44
    static let radius: CGFloat = 16

    static func title(_ size: CGFloat) -> Font { .system(size: size, weight: .bold).width(.expanded) }
    static func body(_ size: CGFloat = 17, _ weight: Font.Weight = .semibold) -> Font { .system(size: size, weight: weight) }

    /// The focus moves on this spring everywhere, so every screen feels the same.
    static let focusSpring = Animation.spring(response: 0.26, dampingFraction: 0.82)
    static let screenSpring = Animation.spring(response: 0.42, dampingFraction: 0.9)
    static let fade = Animation.easeInOut(duration: 0.35)
}

// MARK: - Input

enum CouchMove { case up, down, left, right }
enum CouchButton: Hashable { case a, b, x, y, lb, rb, lt, rt, menu, options }

/// What a screen does with the buttons, and what the hint bar says for them.
struct CouchHint: Identifiable, Equatable {
    var id: CouchButton { button }
    var button: CouchButton
    var title: String
}

struct CouchHandlers {
    /// Called before the spatial move; true when the screen moved the focus itself.
    var move: ((CouchMove) -> Bool)?
    var buttons: [CouchButton: () -> Void] = [:]
    /// The control that takes the focus when the scope opens with none remembered.
    var initialFocus: (() -> String?)?
}

@MainActor
final class CouchFocus: ObservableObject {
    static let shared = CouchFocus()

    @Published private(set) var focused: String?
    /// The pad was used last: the focus ring shows. Touch turns it off.
    @Published private(set) var usingController = false
    @Published private(set) var scope = "root"
    @Published private(set) var hints: [CouchHint] = []
    @Published private(set) var padName: String?
    @Published private(set) var padBattery: Float?
    /// A sheet of the standard interface is up: the pad is left to it (it reads
    /// LibraryController's commands).
    @Published var suspended = false

    struct Item {
        var scope: String
        var frame: CGRect = .zero
        var activate: (() -> Void)?
        var adjust: ((Int) -> Void)?
    }
    private var items: [String: Item] = [:]
    private var handlers: [String: CouchHandlers] = [:]
    private var scopeHints: [String: [CouchHint]] = [:]
    private var stack: [String] = []
    private var remembered: [String: String] = [:]

    // MARK: Scopes

    func enter(_ name: String, handlers: CouchHandlers, hints: [CouchHint]) {
        self.handlers[name] = handlers
        scopeHints[name] = hints
        stack.removeAll { $0 == name }
        stack.append(name)
        activateTop()
    }

    func update(_ name: String, handlers: CouchHandlers) { self.handlers[name] = handlers }

    func setHints(_ hints: [CouchHint], for name: String) {
        scopeHints[name] = hints
        if name == scope, self.hints != hints { self.hints = hints }
    }

    func leave(_ name: String) {
        if name == scope, let focused { remembered[name] = focused }
        stack.removeAll { $0 == name }
        handlers[name] = nil
        if name == scope { activateTop() }
    }

    private func activateTop() {
        guard let top = stack.last else { scope = "root"; focused = nil; hints = []; return }
        if scope != top, let focused { remembered[scope] = focused }
        scope = top
        hints = scopeHints[top] ?? []
        let wanted = remembered[top].flatMap { items[$0]?.scope == top ? $0 : nil }
            ?? handlers[top]?.initialFocus?()
        setFocus(wanted, animated: false)
        // Items register as they appear: settle once the new screen has laid out.
        DispatchQueue.main.async { [weak self] in
            guard let self, self.scope == top else { return }
            if self.focused.flatMap({ self.items[$0] })?.scope != top {
                self.setFocus(self.handlers[top]?.initialFocus?() ?? self.firstItem(in: top), animated: false)
            }
        }
    }

    // MARK: Items

    func register(_ id: String, scope: String, activate: (() -> Void)?, adjust: ((Int) -> Void)?) {
        var item = items[id] ?? Item(scope: scope)
        item.scope = scope; item.activate = activate; item.adjust = adjust
        items[id] = item
    }
    func setFrame(_ frame: CGRect, for id: String) { items[id]?.frame = frame }
    func unregister(_ id: String) { items[id] = nil }
    func isRegistered(_ id: String) -> Bool { items[id] != nil }

    func setFocus(_ id: String?, animated: Bool = true) {
        guard focused != id else { return }
        if animated { withAnimation(Couch.focusSpring) { focused = id } } else { focused = id }
    }

    /// Touch on a control moves the focus there too, so the pad picks up where the finger was.
    func touched(_ id: String) { setFocus(id, animated: false) }

    private func firstItem(in scope: String) -> String? {
        items.filter { $0.value.scope == scope && !$0.value.frame.isEmpty }
            .min { ($0.value.frame.minY, $0.value.frame.minX) < ($1.value.frame.minY, $1.value.frame.minX) }?.key
    }

    // MARK: Dispatch

    func handle(_ move: CouchMove) {
        guard !suspended else { return }
        if let id = focused, let adjust = items[id]?.adjust, move == .left || move == .right {
            adjust(move == .left ? -1 : 1); return
        }
        if handlers[scope]?.move?(move) == true { return }
        guard let id = focused, let from = items[id], from.scope == scope else {
            setFocus(handlers[scope]?.initialFocus?() ?? firstItem(in: scope)); return
        }
        if let next = nearest(from: from.frame, move, excluding: id) { setFocus(next) }
    }

    func handle(_ button: CouchButton) {
        guard !suspended else { return }
        if button == .a, let id = focused, let item = items[id], item.scope == scope, let activate = item.activate {
            activate(); return
        }
        handlers[scope]?.buttons[button]?()
    }

    /// The closest control in the direction: the gap along the move plus three times the
    /// miss across it, so a control straight ahead wins over a nearer one off to the side.
    private func nearest(from a: CGRect, _ move: CouchMove, excluding id: String) -> String? {
        var best: (String, CGFloat)?
        for (key, item) in items where key != id && item.scope == scope && !item.frame.isEmpty {
            let b = item.frame
            let along: CGFloat, across: CGFloat
            switch move {
            case .right:
                guard b.midX > a.midX + 1 else { continue }
                along = max(0, b.minX - a.maxX); across = gap(a.minY, a.maxY, b.minY, b.maxY)
            case .left:
                guard b.midX < a.midX - 1 else { continue }
                along = max(0, a.minX - b.maxX); across = gap(a.minY, a.maxY, b.minY, b.maxY)
            case .down:
                guard b.midY > a.midY + 1 else { continue }
                along = max(0, b.minY - a.maxY); across = gap(a.minX, a.maxX, b.minX, b.maxX)
            case .up:
                guard b.midY < a.midY - 1 else { continue }
                along = max(0, a.minY - b.maxY); across = gap(a.minX, a.maxX, b.minX, b.maxX)
            }
            let centre = (move == .left || move == .right) ? abs(b.midY - a.midY) : abs(b.midX - a.midX)
            let score = along + across * 3 + centre * 0.05
            if best == nil || score < best!.1 { best = (key, score) }
        }
        return best?.0
    }
    private func gap(_ a0: CGFloat, _ a1: CGFloat, _ b0: CGFloat, _ b1: CGFloat) -> CGFloat {
        if b1 < a0 { return a0 - b1 }
        if b0 > a1 { return b0 - a1 }
        return 0
    }

    // MARK: Pad

    private var users = 0
    private var link: CADisplayLink?
    private lazy var tick = CouchTick { [weak self] in MainActor.assumeIsolated { self?.poll() } }
    private var held: Set<CouchButton> = []
    private var heldMove: CouchMove?
    private var moveStarted: CFTimeInterval = 0
    private var moveNext: CFTimeInterval = 0
    private var batteryChecked: CFTimeInterval = 0

    /// A couch screen is up: read the pad. Balanced by release().
    func retain() {
        users += 1
        guard link == nil else { return }
        let link = CADisplayLink(target: tick, selector: #selector(CouchTick.fire))
        link.preferredFrameRateRange = CAFrameRateRange(minimum: 30, maximum: 60, preferred: 60)
        link.add(to: .main, forMode: .common)
        self.link = link
        held = []; heldMove = nil
    }
    func release() {
        users = max(0, users - 1)
        guard users == 0 else { return }
        link?.invalidate(); link = nil
    }

    func touchBegan() {
        if usingController { withAnimation(.easeOut(duration: 0.2)) { usingController = false } }
    }

    private var pad: GCController? {
        GCController.current?.extendedGamepad != nil ? GCController.current
            : GCController.controllers().first { $0.extendedGamepad != nil }
    }

    private func poll() {
        let now = CACurrentMediaTime()
        guard let controller = pad, let g = controller.extendedGamepad else {
            if padName != nil { padName = nil; padBattery = nil }
            return
        }
        if now - batteryChecked > 3 {
            batteryChecked = now
            let name = controller.vendorName ?? controller.productCategory
            if padName != name { padName = name }
            let level = controller.battery.map { $0.batteryState == .unknown ? nil : $0.batteryLevel } ?? nil
            if padBattery != level { padBattery = level }
        }
        guard !suspended else { held = []; heldMove = nil; return }

        // Direction: the D-pad, else the left stick past half way.
        let x = g.dpad.xAxis.value != 0 ? g.dpad.xAxis.value : g.leftThumbstick.xAxis.value
        let y = g.dpad.yAxis.value != 0 ? g.dpad.yAxis.value : g.leftThumbstick.yAxis.value
        var move: CouchMove?
        if abs(x) > 0.5 || abs(y) > 0.5 {
            move = abs(x) > abs(y) ? (x > 0 ? .right : .left) : (y > 0 ? .up : .down)
        }
        if move != heldMove {
            heldMove = move
            if let move {
                moveStarted = now; moveNext = now + 0.38
                fire { self.handle(move) }
            }
        } else if let move, now >= moveNext {
            // Repeat while held, faster the longer it is held.
            moveNext = now + (now - moveStarted > 1.4 ? 0.055 : 0.09)
            fire { self.handle(move) }
        }

        let state: [(CouchButton, Bool)] = [
            (.a, g.buttonA.isPressed), (.b, g.buttonB.isPressed), (.x, g.buttonX.isPressed), (.y, g.buttonY.isPressed),
            (.lb, g.leftShoulder.isPressed), (.rb, g.rightShoulder.isPressed),
            (.lt, g.leftTrigger.value > 0.6), (.rt, g.rightTrigger.value > 0.6),
            (.menu, g.buttonMenu.isPressed), (.options, g.buttonOptions?.isPressed ?? false),
        ]
        for (button, down) in state {
            if down, !held.contains(button) {
                held.insert(button)
                fire { self.handle(button) }
            } else if !down {
                held.remove(button)
            }
        }
    }

    /// The first press after touch only brings the focus ring back.
    private func fire(_ action: () -> Void) {
        if !usingController {
            withAnimation(.easeOut(duration: 0.2)) { usingController = true }
            if focused.flatMap({ items[$0] })?.scope != scope {
                setFocus(handlers[scope]?.initialFocus?() ?? firstItem(in: scope), animated: false)
            }
            return
        }
        action()
    }
}

/// The display link's target (CADisplayLink retains it, not the focus engine).
final class CouchTick: NSObject {
    let body: () -> Void
    init(_ body: @escaping () -> Void) { self.body = body }
    @objc func fire() { body() }
}

// MARK: - Focusable

private struct CouchScopeKey: EnvironmentKey { static let defaultValue = "root" }
extension EnvironmentValues {
    var couchScope: String {
        get { self[CouchScopeKey.self] }
        set { self[CouchScopeKey.self] = newValue }
    }
}

extension View {
    /// Makes this screen a focus scope while it is on screen.
    func couchScope(_ name: String, hints: [CouchHint], handlers: CouchHandlers) -> some View {
        modifier(CouchScopeModifier(name: name, hints: hints, handlers: handlers))
    }

    /// A control the pad can reach. `activate` runs on A (and on tap, when `tap` is true);
    /// `adjust` takes left and right (-1, +1) in place of moving the focus.
    /// `identified: false` leaves the view's identity to its ForEach: in a lazy grid only
    /// that identity reaches ScrollViewReader for rows not built yet.
    func couchFocusable(_ id: String, tap: Bool = true, identified: Bool = true,
                        activate: (() -> Void)? = nil, adjust: ((Int) -> Void)? = nil) -> some View {
        modifier(CouchFocusableModifier(id: id, tap: tap, identified: identified, activate: activate, adjust: adjust))
    }
}

private struct CouchScopeModifier: ViewModifier {
    let name: String
    let hints: [CouchHint]
    let handlers: CouchHandlers
    func body(content: Content) -> some View {
        let focus = CouchFocus.shared
        content
            .environment(\.couchScope, name)
            .onAppear { focus.enter(name, handlers: handlers, hints: hints) }
            .onDisappear { focus.leave(name) }
            .onChange(of: hints) { _, new in focus.setHints(new, for: name) }
            .background(CouchScopeRefresh(name: name, handlers: handlers))
    }
}

/// Keeps a scope's closures current as its screen redraws (they capture its state).
private struct CouchScopeRefresh: View {
    let name: String
    let handlers: CouchHandlers
    var body: some View {
        CouchFocus.shared.update(name, handlers: handlers)
        return Color.clear.frame(width: 0, height: 0).allowsHitTesting(false)
    }
}

/// Whether this control has the focus, for its own styling.
private struct CouchFocusedKey: EnvironmentKey { static let defaultValue = false }
extension EnvironmentValues {
    var couchFocused: Bool {
        get { self[CouchFocusedKey.self] }
        set { self[CouchFocusedKey.self] = newValue }
    }
}

private struct CouchFocusableModifier: ViewModifier {
    let id: String
    let tap: Bool
    let identified: Bool
    let activate: (() -> Void)?
    let adjust: ((Int) -> Void)?
    @Environment(\.couchScope) private var scope
    @ObservedObject private var focus = CouchFocus.shared

    func body(content: Content) -> some View {
        focus.register(id, scope: scope, activate: activate, adjust: adjust)
        let on = focus.focused == id && focus.usingController && focus.scope == scope
        let view = content
            .environment(\.couchFocused, on)
            .contentShape(Rectangle())
            .onTapGesture {
                guard tap, let activate else { return }
                focus.touched(id); activate()
            }
            .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { focus.setFrame($0, for: id) }
            .onDisappear { focus.unregister(id) }
        return Group {
            if identified { view.id(id) } else { view }
        }
    }
}

// MARK: - Touch

/// Watches the window for touches without taking them, to hide the focus ring.
struct CouchTouchSpy: UIViewRepresentable {
    func makeUIView(context: Context) -> SpyView { SpyView() }
    func updateUIView(_ view: SpyView, context: Context) {}

    final class SpyView: UIView {
        private var recognizer: Recognizer?
        override func didMoveToWindow() {
            super.didMoveToWindow()
            if let recognizer { recognizer.view?.removeGestureRecognizer(recognizer); self.recognizer = nil }
            guard let window else { return }
            let r = Recognizer()
            window.addGestureRecognizer(r)
            recognizer = r
        }
    }

    final class Recognizer: UIGestureRecognizer, UIGestureRecognizerDelegate {
        init() {
            super.init(target: nil, action: nil)
            cancelsTouchesInView = false; delaysTouchesBegan = false; delaysTouchesEnded = false
            delegate = self
        }
        override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
            Task { @MainActor in CouchFocus.shared.touchBegan() }
            state = .failed
        }
        func gestureRecognizer(_ g: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool { true }
    }
}

// MARK: - Pieces

/// A controller button, drawn as an Xbox pad labels it whatever pad is connected: the
/// face buttons as dark discs with their coloured letters, the bumpers and triggers as
/// light caps, Menu and View as their marks.
struct CouchGlyph: View {
    let button: CouchButton
    var size: CGFloat = 26

    var body: some View {
        switch button {
        case .a: face("A", Color(couch: 0x6CC24A))
        case .b: face("B", Color(couch: 0xF0584A))
        case .x: face("X", Color(couch: 0x3F97EA))
        case .y: face("Y", Color(couch: 0xF5C531))
        case .lb: cap("LB")
        case .rb: cap("RB")
        case .lt: cap("LT")
        case .rt: cap("RT")
        case .menu: mark("line.3.horizontal")
        case .options: mark("rectangle.on.rectangle")
        }
    }

    private func face(_ letter: String, _ colour: Color) -> some View {
        Text(letter)
            .font(.system(size: size * 0.56, weight: .heavy, design: .rounded))
            .foregroundStyle(colour)
            .frame(width: size, height: size)
            .background(Circle().fill(Color(couch: 0x23262C)))
            .overlay(Circle().strokeBorder(Color.white.opacity(0.22), lineWidth: 1))
    }

    private func cap(_ label: String) -> some View {
        Text(label)
            .font(.system(size: size * 0.42, weight: .heavy, design: .rounded))
            .foregroundStyle(Couch.ground)
            .padding(.horizontal, size * 0.28)
            .frame(minWidth: size * 1.35, minHeight: size * 0.82)
            .background(RoundedRectangle(cornerRadius: size * 0.26, style: .continuous).fill(Couch.text))
    }

    private func mark(_ symbol: String) -> some View {
        Image(systemName: symbol)
            .font(.system(size: size * 0.42, weight: .bold))
            .foregroundStyle(Couch.text)
            .frame(width: size, height: size)
            .background(Circle().fill(Color(couch: 0x23262C)))
            .overlay(Circle().strokeBorder(Color.white.opacity(0.22), lineWidth: 1))
    }
}

/// The bottom bar: what the buttons do on this screen. Shown while a pad is connected.
struct CouchHintBar: View {
    @ObservedObject private var focus = CouchFocus.shared
    var body: some View {
        HStack(spacing: 26) {
            Spacer(minLength: 0)
            ForEach(focus.hints) { hint in
                HStack(spacing: 9) {
                    CouchGlyph(button: hint.button)
                    Text(hint.title).font(Couch.body(15, .medium)).foregroundStyle(Couch.secondary)
                }
                .transition(.opacity)
            }
        }
        .padding(.horizontal, Couch.margin)
        .frame(height: 56)
        .opacity(focus.padName != nil || focus.usingController ? 1 : 0)
        .animation(.easeInOut(duration: 0.2), value: focus.hints)
        .animation(.easeInOut(duration: 0.25), value: focus.padName)
        .allowsHitTesting(false)
    }
}

/// The focus treatment every couch control shares: a lift, and a white ring with a gap
/// in the ground's colour.
struct CouchFocusRing: ViewModifier {
    var radius: CGFloat = Couch.radius
    var lift: CGFloat = 1.05
    @Environment(\.couchFocused) private var focused
    func body(content: Content) -> some View {
        content
            .overlay {
                RoundedRectangle(cornerRadius: radius + 6, style: .continuous)
                    .strokeBorder(Couch.text, lineWidth: 3)
                    .padding(-6)
                    .opacity(focused ? 1 : 0)
            }
            .scaleEffect(focused ? lift : 1)
            .shadow(color: .black.opacity(focused ? 0.55 : 0), radius: focused ? 24 : 0, y: focused ? 14 : 0)
            .zIndex(focused ? 1 : 0)
            .animation(Couch.focusSpring, value: focused)
    }
}

extension View {
    func couchRing(radius: CGFloat = Couch.radius, lift: CGFloat = 1.05) -> some View {
        modifier(CouchFocusRing(radius: radius, lift: lift))
    }
}

/// A button-shaped control: the primary one is amber, the rest are glass on the ground.
struct CouchButtonFace: View {
    let title: String?
    var symbol: String?
    var primary = false
    var height: CGFloat = 60
    @Environment(\.couchFocused) private var focused

    var body: some View {
        HStack(spacing: 12) {
            if let symbol { Image(systemName: symbol).font(.system(size: 19, weight: .bold)) }
            if let title { Text(title).font(Couch.body(20, .bold)) }
        }
        .foregroundStyle(primary ? Couch.onAccent : (focused ? Couch.ground : Couch.text))
        .padding(.horizontal, title == nil ? 0 : 34)
        .frame(minWidth: height, minHeight: height, maxHeight: height)
        .background {
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(primary ? Couch.accent : (focused ? Couch.text : Color.white.opacity(0.12)))
        }
        .couchRing(radius: 14, lift: 1.04)
    }
}

/// A pill in a row of tabs or filters.
struct CouchPill: View {
    let title: String
    var selected = false
    @Environment(\.couchFocused) private var focused

    var body: some View {
        Text(title)
            .font(Couch.body(16, .semibold))
            .foregroundStyle(selected || focused ? Couch.ground : Couch.secondary)
            .padding(.horizontal, 18)
            .frame(height: 42)
            .background(Capsule().fill(selected || focused ? Couch.text : Couch.surface))
            .overlay { Capsule().strokeBorder(Couch.text, lineWidth: 3).padding(-5).opacity(focused ? 1 : 0) }
            .scaleEffect(focused ? 1.05 : 1)
            .animation(Couch.focusSpring, value: focused)
    }
}

/// A shoulder hint beside a row of tabs.
struct CouchShoulder: View {
    let button: CouchButton
    @ObservedObject private var focus = CouchFocus.shared
    var body: some View {
        CouchGlyph(button: button, size: 22)
            .opacity(focus.padName != nil || focus.usingController ? 1 : 0)
            .animation(.easeInOut(duration: 0.2), value: focus.padName)
    }
}
