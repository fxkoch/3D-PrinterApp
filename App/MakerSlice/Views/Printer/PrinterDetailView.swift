import PrinterKit
import SliceKit
import SwiftUI

/// Live dashboard of one printer.
struct PrinterDetailView: View {
    @Environment(AppModel.self) private var app
    let printer: PrinterConnection
    private enum Pending { case cancel, dry }
    /// One confirmation at a time: several confirmation dialogs in one view hierarchy block each other.
    @State private var pending: Pending?
    private var confirmCancel: Bool {
        get { pending == .cancel }
        nonmutating set { pending = newValue ? .cancel : nil }
    }
    private var confirmDry: Bool {
        get { pending == .dry }
        nonmutating set { pending = newValue ? .dry : nil }
    }
    @State private var showFilamentCheck = false
    @State private var showFilamentControl = false
    @State private var editing = false
    @State private var showLive = false
    @State private var showCalibrationResult = false

    private var status: PrinterStatus? { app.printers.status(of: printer) }
    private var model: PrinterModel { app.printers.model(of: printer) }

    var body: some View {
        ScrollView {
            VStack(spacing: Theme.spacing) {
                header
                if let plan = app.pendingCalibrationResult, plan.settings.printer == model {
                    // The test print was sent from the prepare screen, which is closed now: enter the result here.
                    Panel {
                        Label("Testdruck „\(plan.name)“ fertig? Trag ein, welche Stufe am besten aussieht.", systemImage: plan.kind.symbol)
                            .font(.subheadline)
                        HStack {
                            Button("Ergebnis eintragen") { showCalibrationResult = true }
                                .buttonStyle(.borderedProminent)
                                .accessibilityIdentifier("pendingCalibrationResult")
                            Spacer()
                            Button("Später") { app.pendingCalibrationResult = nil }.font(.caption)
                        }
                    }
                }
                if let status {
                    jobPanel(status)
                    Button { showLive = true } label: {
                        Label("Live-Ansicht mit Kamera", systemImage: "video").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("liveButton")
                    temperaturePanel(status)
                    materialPanel(status)
                    machinePanel(status)
                } else if let error = app.printers.errors[printer.id] {
                    offlinePanel(error)
                } else {
                    ProgressView("Verbinde …").padding(.top, 40)
                }
                links
            }
            .padding()
        }
        .background(Color(.systemGroupedBackground))
        .navigationTitle(printer.name)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button("Bearbeiten") { editing = true }
            }
        }
        .sheet(isPresented: $editing) { PrinterEditView(existing: printer) }
        .sheet(isPresented: $showFilamentCheck) { FilamentCheckView(printer: printer) }
        .sheet(isPresented: $showFilamentControl) { FilamentControlView(printer: printer) }
        .sheet(isPresented: $showCalibrationResult, onDismiss: {
            // Done once a value for this test is saved.
            if let plan = app.pendingCalibrationResult,
               CalibrationBook.shared.result(plan.kind, printer: plan.settings.printer, filament: plan.filament.name).map({ $0.date > Date().addingTimeInterval(-600) }) == true {
                app.pendingCalibrationResult = nil
            }
        }) {
            if let plan = app.pendingCalibrationResult { CalibrationResultSheet(plan: plan) }
        }
        .fullScreenCover(isPresented: $showLive) { LivePrintView(printer: printer) }
        .confirmationDialog(pending == .dry ? "Trocknen starten?" : "Druck wirklich abbrechen?",
                            isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }), titleVisibility: .visible) {
            switch pending {
            case .cancel:
                Button("Druck abbrechen", role: .destructive) {
                    Task { await app.printers.perform(on: printer, "Druck abgebrochen") { try await $0.cancel() } }
                }
            case .dry:
                if let u1 = app.printers.driver(for: printer) as? MoonrakerClient, u1.hasMultiACE,
                   let plan = DryingAdvice.plan(types: (status?.filaments ?? []).filter(\.present).compactMap(\.type)) {
                    Button("Starten: \(plan.summary)") {
                        Task { await app.printers.perform(on: printer, "Trocknen gestartet (\(plan.summary))") { _ in
                            try await u1.setACEDrying(true, temperature: plan.temperature, minutes: plan.minutes)
                        } }
                    }
                } else if let lan = app.printers.driver(for: printer) as? AnycubicLANClient,
                   let plan = DryingAdvice.plan(types: (status?.filaments ?? []).filter(\.present).compactMap(\.type)) {
                    Button("Starten: \(plan.summary)") {
                        Task { await app.printers.perform(on: printer, "Trocknen gestartet (\(plan.summary))") { _ in
                            try await lan.setDrying(true, temperature: plan.temperature, minutes: plan.minutes)
                        } }
                    }
                }
            case nil:
                EmptyView()
            }
        } message: {
            if pending == .dry, let plan = DryingAdvice.plan(types: (status?.filaments ?? []).filter(\.present).compactMap(\.type)) {
                Text(plan.explanation + " Der ACE heizt dabei auf. Spulen dürfen im Fach bleiben.")
            }
        }
        .alert(app.printers.actionFailure?.title ?? "", isPresented: Binding(
            get: { app.printers.actionFailure?.printerID == printer.id },
            set: { if !$0 { app.printers.actionFailure = nil } })) {
            Button("OK", role: .cancel) {}
        } message: { Text(app.printers.actionFailure?.message ?? "") }
        .refreshable { await app.printers.refresh(printer) }
        .onAppear { app.printers.selectedID = printer.id }
    }

    private var header: some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(model.displayName).font(.headline)
                if app.expertMode {
                    Text("\(printer.hostOnly) · \(printer.kind.displayName)").font(.caption).foregroundStyle(.secondary)
                    if let fw = status?.firmware { Text("Firmware \(fw)").font(.caption2).foregroundStyle(.tertiary) }
                }
            }
            Spacer()
            if app.printers.isRemote(printer) {
                NavigationLink { RemoteAccessView() } label: { StatusBadge(text: "Unterwegs", color: .blue) }
                    .accessibilityIdentifier("remoteBadge")
            } else {
                StatusBadge(text: app.printers.isOnline(printer) ? "Online" : "Offline",
                            color: app.printers.isOnline(printer) ? .green : .secondary)
            }
        }
    }

    private func jobPanel(_ s: PrinterStatus) -> some View {
        Panel(title: "Auftrag", systemImage: "printer") {
            HStack(spacing: 16) {
                ZStack {
                    Circle().stroke(Color(.tertiarySystemFill), lineWidth: 9)
                    Circle()
                        .trim(from: 0, to: s.progress)
                        .stroke(s.state.color, style: StrokeStyle(lineWidth: 9, lineCap: .round))
                        .rotationEffect(.degrees(-90))
                    Text("\(Int(s.progress * 100)) %").font(.system(.title3, design: .rounded).weight(.semibold)).monospacedDigit()
                }
                .frame(width: 86, height: 86)
                .animation(.easeInOut, value: s.progress)
                VStack(alignment: .leading, spacing: 5) {
                    StatusBadge(text: s.state.displayName, color: s.state.color)
                    if let file = s.fileName { Text(file).font(.subheadline).lineLimit(2) }
                    if let layer = s.currentLayer, let total = s.totalLayers, total > 0 {
                        Label("Schicht \(layer) / \(total)", systemImage: "square.3.layers.3d").font(.caption)
                    }
                    if let remaining = s.remainingSeconds {
                        Label("noch \(Format.duration(remaining))", systemImage: "clock").font(.caption)
                    }
                    if let message = s.stateMessage { Text(message).font(.caption).foregroundStyle(.orange) }
                }
                Spacer(minLength: 0)
            }
            if let advice = PrintRecovery.advice(for: s) { recoveryCard(advice) }
            if s.isIdle, s.state == .error || s.state == .cancelled {
                // The printer is idle again: this is the result of the last job, there is nothing left to cancel.
                VStack(alignment: .leading, spacing: 6) {
                    Label(s.state == .error ? "Der letzte Auftrag ist fehlgeschlagen." : "Der letzte Auftrag wurde abgebrochen.", systemImage: "info.circle")
                        .font(.footnote)
                    if s.state == .error {
            Button { showFilamentCheck = true } label: { Label("Filament prüfen", systemImage: "stethoscope") }
                            .buttonStyle(.bordered).font(.footnote)
                    }
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
            }
            if (s.state == .printing || s.state == .paused || s.state == .error) && !s.isIdle {
                HStack {
                    if s.state == .printing {
                        Button {
                            Task { await app.printers.perform(on: printer, "Druck pausiert") { try await $0.pause() } }
                        } label: { Label("Pause", systemImage: "pause.fill").frame(maxWidth: .infinity) }
                    } else if s.state == .paused {
                        Button {
                            Task { await app.printers.perform(on: printer, "Druck fortgesetzt") { try await $0.resume() } }
                        } label: { Label("Fortsetzen", systemImage: "play.fill").frame(maxWidth: .infinity) }
                    }
                    Button(role: .destructive) { confirmCancel = true } label: {
                        Label("Abbrechen", systemImage: "stop.fill").frame(maxWidth: .infinity)
                    }
                }
                .buttonStyle(.bordered)
            }
        }
    }

    /// Whether resuming makes sense after a pause or error, with the steps to take first.
    private func recoveryCard(_ advice: PrintRecovery) -> some View {
        let (color, icon): (Color, String) = switch advice.verdict {
        case .resume: (.green, "play.circle")
        case .checkFirst: (.orange, "exclamationmark.circle")
        case .discard: (.red, "xmark.octagon")
        }
        return VStack(alignment: .leading, spacing: 6) {
            Label(advice.title, systemImage: icon).font(.headline).foregroundStyle(color)
            ForEach(advice.reasons, id: \.self) { Text($0).font(.footnote).foregroundStyle(.secondary) }
            ForEach(Array(advice.steps.enumerated()), id: \.offset) { i, step in
                Text("\(i + 1). \(step)").font(.footnote)
            }
            if FilamentCheck.isFilamentMessage(status?.stateMessage) {
                Button { showFilamentCheck = true } label: { Label("Filament prüfen", systemImage: "stethoscope") }
                    .buttonStyle(.bordered).font(.footnote)
            }
            HStack {
                if advice.verdict != .discard, status?.state == .paused {
                    Button {
                        Task { await app.printers.perform(on: printer, "Druck fortgesetzt") { try await $0.resume() } }
                    } label: { Label("Fortsetzen", systemImage: "play.fill") }
                        .buttonStyle(.bordered)
                }
                if advice.verdict == .discard {
                    Button(role: .destructive) { confirmCancel = true } label: { Label("Jetzt abbrechen", systemImage: "stop.fill") }
                        .buttonStyle(.borderedProminent)
                        .accessibilityIdentifier("recoveryCancel")
                } else {
                    Button(role: .destructive) { confirmCancel = true } label: { Label("Abbrechen", systemImage: "stop.fill") }
                        .buttonStyle(.bordered)
                        .accessibilityIdentifier("recoveryCancel")
                }
            }
            .font(.footnote)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
        .accessibilityIdentifier("recoveryAdvice")
    }

    private func temperaturePanel(_ s: PrinterStatus) -> some View {
        Panel(title: "Temperaturen", systemImage: "thermometer.medium") {
            let columns = [GridItem(.flexible()), GridItem(.flexible()), GridItem(.flexible())]
            LazyVGrid(columns: columns, alignment: .leading, spacing: 10) {
                ForEach(Array(s.tools.enumerated()), id: \.offset) { i, heater in
                    Metric(value: "\(Int(heater.temperature))° / \(Int(heater.target))°",
                           caption: s.tools.count > 1 ? "Düse T\(i + 1)" : "Düse", systemImage: "flame")
                }
                Metric(value: "\(Int(s.bed.temperature))° / \(Int(s.bed.target))°", caption: "Bett", systemImage: "square.fill")
                if let chamber = s.chamber {
                    Metric(value: Format.temp(chamber.temperature), caption: "Kammer", systemImage: "cube.transparent")
                }
            }
            if let air = s.purifier {
                Divider()
                VStack(alignment: .leading, spacing: 6) {
                    Label("Haube: \(air.mode)", systemImage: "wind")
                        .font(.subheadline.weight(.semibold))
                    HStack {
                        Metric(value: "\(Int((air.innerSpeed * 100).rounded())) %", caption: "Filterlüfter", systemImage: "fanblades")
                        Metric(value: "\(Int((air.exhaustSpeed * 100).rounded())) %", caption: "Abluft", systemImage: "arrow.up.right.square")
                    }
                    .accessibilityIdentifier("purifierStatus")
                    Text(String(format: "Filter: %.0f von 720 Betriebsstunden.", air.innerHours))
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            if app.expertMode, s.state != .printing, s.state != .paused {
                Menu {
                    ForEach(["PLA", "PETG", "ABS", "TPU"], id: \.self) { type in
                        if let f = FilamentLibrary.bestMatch(type: type, printer: model) {
                            Button("\(type): \(f.nozzleTemp)° / \(f.bedTemp)°") {
                                Task {
                                    await app.printers.perform(on: printer, "Vorheizen \(type)") { driver in
                                        try await driver.preheat(bed: f.bedTemp, nozzle: f.nozzleTemp)
                                    }
                                }
                            }
                        }
                    }
                    Button("Abkühlen", role: .destructive) {
                        Task {
                            await app.printers.perform(on: printer, "Heizungen aus") { driver in
                                try await driver.setBedTemperature(0)
                                for t in 0..<max(1, s.tools.count) { try await driver.setToolTemperature(tool: t, 0) }
                            }
                        }
                    }
                } label: {
                    Label("Vorheizen", systemImage: "flame").font(.subheadline)
                }
            }
        }
    }

    private func materialPanel(_ s: PrinterStatus) -> some View {
        Panel(title: s.ace != nil ? "ACE Pro 2 (multiACE)" : (model == .kobraS1 ? "ACE Pro" : (model == .bambuP1S ? "AMS" : (model == .bambuA1 ? "AMS lite" : "Filament"))), systemImage: "circle.hexagongrid") {
            if s.filaments.isEmpty {
                Text("Der Drucker meldet kein Filament.").font(.caption).foregroundStyle(.secondary)
            } else {
                HStack(spacing: 10) {
                    ForEach(Array(s.filaments.prefix(4).enumerated()), id: \.offset) { i, f in
                        VStack(spacing: 4) {
                            Swatch(color: f.present ? (f.color ?? "#888888") : "#E5E5EA", label: "\(i + 1)",
                                   selected: s.activeTool == i || s.filamentBox?.activeSlot == i, size: 36)
                            Text(f.present ? (f.type ?? "?") : "leer").font(.caption2.weight(.medium)).lineLimit(1)
                        }
                        .frame(maxWidth: .infinity)
                    }
                }
            }
            if let ace = s.ace { aceDetails(ace) }
            Button { showFilamentCheck = true } label: { Label("Filament prüfen", systemImage: "stethoscope") }
                .font(.subheadline)
                .accessibilityIdentifier("filamentCheckButton")
            Button { showFilamentControl = true } label: { Label("Filament bedienen (laden, entladen, extrudieren)", systemImage: "arrow.up.and.down.circle") }
                .font(.subheadline)
                .accessibilityIdentifier("filamentControlButton")
            if let box = s.filamentBox {
                Divider()
                HStack {
                    if let h = box.humidity { Metric(value: "\(Int(h)) %", caption: "Feuchte", systemImage: "humidity") }
                    if let t = box.temperature { Metric(value: Format.temp(t), caption: "Box", systemImage: "thermometer") }
                    Metric(value: box.drying ? "\(Int(box.dryingRemainingMinutes ?? 0)) min" : "aus", caption: "Trocknen",
                           systemImage: "sun.max")
                }
                if let u1 = app.printers.driver(for: printer) as? MoonrakerClient, u1.hasMultiACE {
                    let plan = DryingAdvice.plan(types: s.filaments.filter(\.present).compactMap(\.type))
                    Button(box.drying ? "Trocknen beenden" : (plan.map { "Trocknen starten (\($0.summary))" } ?? "Trocknen starten")) {
                        if box.drying {
                            Task { await app.printers.perform(on: printer, "Trocknen beendet") { _ in try await u1.setACEDrying(false) } }
                        } else {
                            confirmDry = true
                        }
                    }
                    .font(.subheadline)
                    .disabled((!box.drying && plan == nil) || s.state == .printing || s.state == .paused)
                    .accessibilityIdentifier("dryButton")
                    if !box.drying, let plan {
                        Text(plan.explanation).font(.caption).foregroundStyle(.secondary)
                    }
                }
                #if canImport(Network)
                if let lan = app.printers.driver(for: printer) as? AnycubicLANClient {
                    let plan = DryingAdvice.plan(types: s.filaments.filter(\.present).compactMap(\.type))
                    Button(box.drying ? "Trocknen beenden" : (plan.map { "Trocknen starten (\($0.summary))" } ?? "Trocknen starten")) {
                        if box.drying {
                            Task { await app.printers.perform(on: printer, "Trocknen beendet") { _ in try await lan.setDrying(false) } }
                        } else {
                            confirmDry = true
                        }
                    }
                    .font(.subheadline)
                    .disabled(!box.drying && plan == nil)
                    .accessibilityIdentifier("dryButton")
                    if !box.drying, let plan {
                        Text(plan.explanation).font(.caption).foregroundStyle(.secondary)
                    }
                }
                #endif
            }
        }
    }

    /// multiACE: operating mode and the spools in the ACE slots (including those not yet assigned to a tool head).
    private func aceDetails(_ ace: PrinterStatus.MultiACE) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Divider()
            Text(ace.isMultiMode ? "Modus: Mehrfarbig – jeder Druckkopf bekommt sein Filament aus dem ACE."
                                 : "Modus: Normal – der ACE wird nicht für den Druck genutzt.")
                .font(.caption).foregroundStyle(.secondary)
                .accessibilityIdentifier("aceMode")
            // Which ACE slot feeds which head (read only).
            ForEach(Array(ace.headSlots.enumerated()), id: \.offset) { head, source in
                if let source {
                    Text("Kopf \(head + 1) ← Fach \(source.index + 1)" + (source.material.map { " (\($0))" } ?? ""))
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
            ForEach(ace.units, id: \.index) { unit in
                Text(unit.connected ? "\(unit.model) – Slots" : "\(unit.model) – nicht verbunden").font(.caption.weight(.semibold))
                HStack(spacing: 10) {
                    ForEach(unit.slots, id: \.index) { slot in
                        VStack(spacing: 4) {
                            Swatch(color: slot.present ? (slot.color ?? "#888888") : "#E5E5EA", label: "\(slot.index + 1)", selected: false, size: 30)
                            Text(slot.present ? (slot.material ?? "Spule") : "leer").font(.caption2).lineLimit(1)
                        }
                        .frame(maxWidth: .infinity)
                    }
                }
            }
        }
    }

    private func machinePanel(_ s: PrinterStatus) -> some View {
        Panel(title: "Gerät", systemImage: "gearshape") {
            if app.expertMode {
                HStack {
                    if let fan = s.fanPercent { Metric(value: "\(Int(fan)) %", caption: "Bauteillüfter", systemImage: "fan") }
                    if let aux = s.auxFanPercent { Metric(value: "\(Int(aux)) %", caption: "Zusatzlüfter", systemImage: "wind") }
                    if let mode = s.speedMode {
                        Metric(value: SpeedControl.modeNames[min(max(mode, 0), 3)], caption: "Tempo", systemImage: "speedometer")
                    } else if let percent = s.speedPercent {
                        Metric(value: "\(Int(percent)) %", caption: "Tempo", systemImage: "speedometer")
                    }
                }
            }
            SpeedPanel(printer: printer, status: s)
            if app.printers.driver(for: printer).hasLight {
                Toggle(isOn: Binding(get: { s.lightOn ?? false }, set: { on in
                    Task { await app.printers.perform(on: printer, on ? "Licht an" : "Licht aus") { try await $0.setLight(on) } }
                })) {
                    Label("Beleuchtung", systemImage: "lightbulb")
                }
            }
        }
    }

    private func offlinePanel(_ error: String) -> some View {
        Panel(title: "Nicht erreichbar", systemImage: "wifi.exclamationmark") {
            Text(error).font(.callout).foregroundStyle(.secondary)
            Text(printer.kind == .anycubicLAN
                 ? "Am Kobra S1: Einstellungen → Netzwerk → LAN-Modus einschalten. iPhone und Drucker müssen im selben WLAN sein."
                 : printer.kind == .bambuLAN
                 ? "Am \(model.shortName): Einstellungen → WLAN → LAN-Modus einschalten und prüfen, dass Seriennummer und Zugangscode (steht dort auch) stimmen. iPhone und Drucker müssen im selben WLAN sein."
                 : "Prüfe, ob der Drucker eingeschaltet und im selben WLAN ist.")
                .font(.caption).foregroundStyle(.secondary)
            HStack {
                Button("Erneut versuchen") { Task { await app.printers.refresh(printer) } }.buttonStyle(.bordered)
                Spacer()
                NavigationLink { RemoteAccessView() } label: {
                    Label(RemoteAccess.tailnetAddress() == nil ? "Unterwegs? Fernzugriff" : "Fernzugriff prüfen", systemImage: "globe")
                }
                .font(.subheadline)
                .accessibilityIdentifier("offlineRemoteAccess")
            }
        }
    }

    private var links: some View {
        VStack(spacing: 0) {
            NavigationLink { CalibrationHomeView(printer: printer, model: model) } label: {
                LinkRow(title: "Kalibrieren", icon: "slider.horizontal.below.rectangle")
            }
            .accessibilityIdentifier("calibrateLink")
            Divider().padding(.leading, 44)
            NavigationLink { TroubleshootView(printer: printer, model: model) } label: {
                LinkRow(title: "Druckproblem lösen", icon: "stethoscope")
            }
            .accessibilityIdentifier("troubleshootLink")
            Divider().padding(.leading, 44)
            if app.expertMode {
                NavigationLink { CalibrationView(printer: printer) } label: {
                    LinkRow(title: "Kalibrierdaten", icon: "level")
                }
                Divider().padding(.leading, 44)
            }
            NavigationLink { LogView(source: printer.name) } label: {
                LinkRow(title: "Protokoll & Fehler", icon: "list.bullet.rectangle")
            }
        }
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: Theme.corner, style: .continuous))
    }
}

private struct LinkRow: View {
    let title: String
    let icon: String

    var body: some View {
        HStack {
            Image(systemName: icon).frame(width: 24).foregroundStyle(Color.accentColor)
            Text(title).foregroundStyle(.primary)
            Spacer()
            Image(systemName: "chevron.right").font(.caption).foregroundStyle(.tertiary)
        }
        .padding(14)
        .contentShape(Rectangle())
    }
}

/// Refreshing webcam snapshot (Moonraker webcam config).
struct CameraView: View {
    let driver: PrinterDriver
    let active: Bool
    @State private var image: UIImage?
    @State private var snapshotURL: URL?
    @State private var unavailable = false

    var body: some View {
        Group {
            if let image {
                Image(uiImage: image).resizable().scaledToFit()
                    .clipShape(RoundedRectangle(cornerRadius: Theme.corner, style: .continuous))
            } else if !unavailable {
                RoundedRectangle(cornerRadius: Theme.corner).fill(Color(.tertiarySystemFill))
                    .aspectRatio(16 / 9, contentMode: .fit)
                    .overlay { ProgressView() }
            }
        }
        .task(id: active) {
            guard let moonraker = driver as? MoonrakerClient else { unavailable = true; return }
            if snapshotURL == nil {
                snapshotURL = try? await moonraker.webcamSnapshotURL()
                if snapshotURL == nil { unavailable = true; return }
            }
            var lastWake = Date.distantPast
            repeat {
                // The U1's stock camera goes to sleep unless it is woken every few seconds.
                if Date().timeIntervalSince(lastWake) > 8 {
                    lastWake = Date()
                    await moonraker.wakeCamera()
                }
                if let url = snapshotURL, let response = try? await URLSession.shared.data(from: url),
                   let img = UIImage(data: response.0) {
                    image = img
                }
                try? await Task.sleep(nanoseconds: UInt64((active ? 1 : 10) * 1_000_000_000))
            } while !Task.isCancelled
        }
    }
}
