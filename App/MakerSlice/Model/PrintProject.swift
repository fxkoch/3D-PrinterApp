import Foundation
import Observation
import PrinterKit
import SliceKit

/// One model being prepared for printing: arrangement, settings, slice result.
@MainActor
@Observable
final class PrintProject: Identifiable {
    let id = UUID()
    let name: String
    let imported: ImportedModel

    /// Objects per plate (index 0 = plate 1). Every plate is arranged on the bed.
    private(set) var plates: [[ModelObject]] = [[]]
    /// The plate shown, sliced and printed.
    var currentPlate = 1 {
        didSet {
            if currentPlate != oldValue { refreshRecommendations() }
        }
    }
    var plateCount: Int { plates.count }
    /// Objects on the current plate.
    var objects: [ModelObject] { plates[min(max(currentPlate, 1), plates.count) - 1] }
    var allObjects: [ModelObject] { plates.flatMap { $0 } }
    var settings: PrintSettings {
        didSet {
            if settings.printer != oldValue.printer { redistributeAll() }
            if settings != oldValue { invalidate() }
        }
    }

    enum SliceState {
        case idle
        case slicing(phase: String, fraction: Double)
        case done(SliceJob.Output)
        case failed(String)
    }

    private var plateStates: [Int: SliceState] = [:]
    /// Slice state of the current plate.
    var state: SliceState { plateStates[currentPlate] ?? .idle }
    func state(ofPlate plate: Int) -> SliceState { plateStates[plate] ?? .idle }
    private(set) var warning: String?
    private(set) var recommendations: [Recommendation] = []
    private(set) var analyzing = false
    /// Recommendations the user dismissed for this project.
    var dismissed: Set<String> = []

    /// Colours the downloaded model uses, as defined in its file.
    var modelColors: [ModelColor] { imported.modelColors }
    /// File colour → printer slot.
    private(set) var colorMap: [Int: Int] = [:]
    /// True until the user has chosen filaments for a multi-colour model.
    var needsColorSetup = false

    /// Set when this project is a calibration print (fixed settings, built-in slicer only).
    var calibration: CalibrationPlan?

    /// What is special in the profile the downloaded model brings along; shown to the user before anything is taken over.
    private(set) var profileReport: ProfileReport?
    /// Settings the app picked for this model by itself (with the settings before, for undo).
    private(set) var autoTuned: AutoTuneResult?
    private(set) var autoTuning = false
    /// Slots of the objects before the automatic tuning moved them (for undo).
    @ObservationIgnored private var toolsBeforeAutoTune: [ModelObject.ID: ModelObject] = [:]
    /// Tuning waits for the colour mapping and the profile question.
    @ObservationIgnored private var pendingAutoTune = false

    @ObservationIgnored private var sliceTasks: [Int: Task<Void, Never>] = [:]
    /// Plates still waiting while "alle Platten slicen" runs.
    @ObservationIgnored private var sliceQueue: [Int] = []
    @ObservationIgnored private var queueCloud: CloudSliceConfig?
    @ObservationIgnored private var adviceTask: Task<Void, Never>?
    @ObservationIgnored var loadedTypes: [String?] = []
    /// Humidity in the ACE Pro dryer, if the printer reports it.
    @ObservationIgnored var dryerHumidity: Double?

    /// `useModelMaterials`: take the filaments the file names (PLA …). Without it the filaments already in `base` stay – the ones loaded in the printer.
    init(name: String, imported: ImportedModel, settings base: PrintSettings, useModelMaterials: Bool = true) {
        self.name = name
        self.imported = imported
        var s = base
        if let project = imported.projectSettings {
            if useModelMaterials { s.applyMaterials(project) }
            let report = ProfileAdvisor.analyze(project: project, settings: s)
            if !report.isEmpty { profileReport = report }
        }
        settings = s
        layoutImported()
        if imported.isMultiColor {
            // Multi-colour model: keep the file's numbering where possible and ask which filament prints which colour.
            let map = ColorMapper.suggest(colors: imported.modelColors, slotColors: s.filaments.map(\.color))
            applyColorMap(map)
            needsColorSetup = true
        }
        if imported.hasPaintedColors {
            warning = "Das Modell enthält Farbbemalung. Sie wird nicht übernommen – jedes Objekt wird mit einem Slot gedruckt."
        }
    }

    /// Takes over the chosen differences of the model's profile.
    func applyProfile(_ changes: [ProfileChange]) {
        settings = ProfileAdvisor.apply(changes, to: settings)
        profileReport = nil
        if pendingAutoTune { autoOptimize() }
    }

    func dismissProfile() {
        profileReport = nil
        if pendingAutoTune { autoOptimize() }
    }

    /// Offers the differences of a profile file (OrcaSlicer/Bambu process or filament JSON) to take over – nothing changes
    /// before the user has chosen. Returns a message when there is nothing to offer.
    func offerProfile(_ data: Data) -> String? {
        guard let project = ProjectSettings.fromConfig(data) else { return "Die Datei ist kein Slicer-Profil (JSON von OrcaSlicer oder Bambu Studio)." }
        let report = ProfileAdvisor.analyze(project: project, settings: settings)
        guard !report.isEmpty else { return "Das Profil unterscheidet sich nicht von deinen Einstellungen." }
        profileReport = report
        return nil
    }

    var output: SliceJob.Output? { output(ofPlate: currentPlate) }

    func output(ofPlate plate: Int) -> SliceJob.Output? {
        if case .done(let o) = state(ofPlate: plate) { return o }
        return nil
    }

    var isSlicing: Bool {
        plateStates.values.contains { if case .slicing = $0 { return true } else { return false } }
    }

    /// Plates that hold at least one object.
    var filledPlates: [Int] { plates.indices.filter { !plates[$0].isEmpty }.map { $0 + 1 } }

    var usedTools: [Int] {
        Array(objects.reduce(into: Set<Int>()) { $0.formUnion($1.allTools) }).sorted()
    }

    /// True when the plate prints in more than one colour (several objects, parts or colour changes).
    var isMultiColor: Bool { usedTools.count > 1 }

    var openRecommendations: [Recommendation] {
        recommendations.filter { $0.action != nil && !dismissed.contains($0.id) }
    }

    // MARK: - Undo

    /// Arrangements before the last edits of the objects (move, turn, tip, scale, copy, delete, arrange, cut).
    @ObservationIgnored private var undoStack: [(plates: [[ModelObject]], plate: Int)] = []
    /// Number of steps that can be undone (observed, for the button).
    private(set) var undoSteps = 0

    /// Remembers the arrangement before an edit. Meshes are shared copy-on-write, so a step costs little memory.
    private func rememberForUndo() {
        undoStack.append((plates, currentPlate))
        if undoStack.count > 20 { undoStack.removeFirst() }
        undoSteps = undoStack.count
    }

    /// Puts the objects back as they were before the last edit.
    func undo() {
        guard let last = undoStack.popLast() else { return }
        undoSteps = undoStack.count
        plates = last.plates
        currentPlate = min(max(last.plate, 1), plates.count)
        invalidate()
        placementChanged(plate: currentPlate - 1)
    }

    // MARK: - Editing

    private func locate(_ id: ModelObject.ID) -> (plate: Int, index: Int)? {
        for (p, list) in plates.enumerated() {
            if let i = list.firstIndex(where: { $0.id == id }) { return (p, i) }
        }
        return nil
    }

    func setTool(_ tool: Int, for objectID: ModelObject.ID) {
        guard let loc = locate(objectID) else { return }
        plates[loc.plate][loc.index].tool = tool
        changed(plate: loc.plate + 1)
    }

    /// Assigns the file's colours to printer slots and moves every object/part to its slot.
    func applyColorMap(_ map: [Int: Int]) {
        colorMap = map
        for p in plates.indices {
            for i in plates[p].indices { plates[p][i] = plates[p][i].applyingColorMap(map) }
        }
        changed()
    }

    /// Prints a file colour with a slot and loads the matching material profile (type of the file, colour of the file).
    func assign(color: ModelColor, toSlot slot: Int) {
        var map = colorMap
        map[color.tool] = slot
        applyColorMap(map)
        guard settings.filaments.indices.contains(slot) else { return }
        if let type = color.type, var f = FilamentLibrary.bestMatch(type: type, vendor: color.vendor, printer: settings.printer) {
            f.color = color.colorHex
            settings.filaments[slot] = f
        } else {
            settings.filaments[slot].color = color.colorHex
        }
    }

    func finishColorSetup() {
        needsColorSetup = false
        if pendingAutoTune { autoOptimize() }
    }
    func reopenColorSetup() { needsColorSetup = true }

    /// Height-based colour changes of an object (sorted, one per height).
    func setColorChanges(_ changes: [ColorChange], for objectID: ModelObject.ID) {
        guard let loc = locate(objectID) else { return }
        var seen = Set<Double>()
        plates[loc.plate][loc.index].colorChanges = changes.sorted { $0.z < $1.z }.filter { seen.insert($0.z).inserted }
        changed(plate: loc.plate + 1)
    }

    /// Slot of a coloured part (multi-colour 3MF).
    func setPartTool(_ tool: Int, part: Int, for objectID: ModelObject.ID) {
        guard let loc = locate(objectID), plates[loc.plate][loc.index].parts.indices.contains(part) else { return }
        plates[loc.plate][loc.index].parts[part].tool = tool
        changed(plate: loc.plate + 1)
    }

    func remove(_ objectID: ModelObject.ID) {
        guard let loc = locate(objectID) else { return }
        rememberForUndo()
        plates[loc.plate].remove(at: loc.index)
        changed(plate: loc.plate + 1)
    }

    func duplicate(_ objectID: ModelObject.ID) {
        guard let loc = locate(objectID) else { return }
        rememberForUndo()
        var copy = plates[loc.plate][loc.index]
        copy.id = UUID()
        put([copy], preferred: loc.plate)
    }

    func rotate(_ objectID: ModelObject.ID, degrees: Double) {
        transformInPlace(objectID, .rotationZ(degrees * .pi / 180))
    }

    func scale(_ objectID: ModelObject.ID, factor: Double) {
        transformInPlace(objectID, .scale(Vec3(factor, factor, factor)))
    }

    /// Tips the object over by `degrees` around the bed's X axis (forwards/backwards) or Y axis (sideways).
    func tilt(_ objectID: ModelObject.ID, aroundX: Bool, degrees: Double) {
        let a = degrees * .pi / 180
        transformInPlace(objectID, aroundX ? .rotationX(a) : .rotationY(a))
    }

    /// Lays the object on one of its faces (see `TriangleMesh.lyingFaces`), at the same place on the bed.
    func lay(_ objectID: ModelObject.ID, on face: LyingFace) {
        transformInPlace(objectID, face.rotation)
    }

    /// Moves one object by (dx, dy) mm; the others stay where they are.
    func move(_ objectID: ModelObject.ID, dx: Double, dy: Double) {
        guard let loc = locate(objectID) else { return }
        rememberForUndo()
        plates[loc.plate][loc.index] = plates[loc.plate][loc.index].moved(dx: dx, dy: dy, bedSize: settings.bedSize)
        placementChanged(plate: loc.plate)
    }

    /// Puts the centre of one object at (x, y) on the bed.
    func place(_ objectID: ModelObject.ID, centerX x: Double, centerY y: Double) {
        guard let loc = locate(objectID) else { return }
        let c = plates[loc.plate][loc.index].boundingBox.center
        move(objectID, dx: x - c.x, dy: y - c.y)
    }

    /// Rotation, scale or tilt about the object's own centre; it stays where it is and only moves back onto the bed
    /// when it would stick out. The rest of the plate is not rearranged.
    func transformInPlace(_ objectID: ModelObject.ID, _ t: Transform3D) {
        guard let loc = locate(objectID) else { return }
        rememberForUndo()
        plates[loc.plate][loc.index] = plates[loc.plate][loc.index].transformedInPlace(t, bedSize: settings.bedSize)
        placementChanged(plate: loc.plate)
    }

    /// Objects that overlap another one on the plate (shown, not moved: the user may want them close).
    private(set) var overlapping: Set<ModelObject.ID> = []

    private func placementChanged(plate: Int) {
        let list = plates[plate]
        var hits = Set<ModelObject.ID>()
        for i in list.indices {
            for j in list.indices where j > i && PlateArranger.hasOverlap([list[i], list[j]], tolerance: 0.5) {
                hits.insert(list[i].id); hits.insert(list[j].id)
            }
        }
        overlapping = hits
        let tooBig = list.contains { o in
            let s = o.boundingBox.size
            return s.x > settings.bedSize || s.y > settings.bedSize || s.z > settings.maxHeight
        }
        warning = tooBig ? tooLargeWarning
            : (hits.isEmpty ? nil : "Objekte überlappen sich. Verschiebe sie oder tippe auf „Automatisch anordnen“.")
        changed(plate: plate + 1)
    }

    /// Replaces the shape of a simple (one-colour) object, e.g. with a reinforced variant.
    func replaceMesh(_ objectID: ModelObject.ID, with mesh: TriangleMesh) {
        guard let loc = locate(objectID) else { return }
        rememberForUndo()
        var list = plates[loc.plate]
        list[loc.index].mesh = mesh
        list[loc.index].volumes = []
        rearrangePlate(loc.plate, list)
    }

    /// Lays the object on its best face: the most contact with the bed and the least overhang.
    func layFlat(_ objectID: ModelObject.ID) {
        guard let loc = locate(objectID), let best = plates[loc.plate][loc.index].mesh.lyingFaces(limit: 1, supportAngle: settings.supportAngle).first else { return }
        lay(objectID, on: best)
    }

    /// Arranges the current plate again; what no longer fits moves to the next plates.
    func autoArrange() {
        rememberForUndo()
        rearrangePlate(currentPlate - 1, objects)
    }

    /// Distributes all objects over as few plates as possible.
    func redistributeAll() {
        let all = allObjects.map { o -> ModelObject in var c = o; c.plate = nil; return c }
        let layout = PlateArranger.distribute(all, bedSize: settings.bedSize)
        plates = layout.plates.isEmpty ? [[]] : layout.plates
        if !layout.unplaceable.isEmpty { plates[0] += layout.unplaceable.map { var o = $0; o.plate = 1; return o } }
        warning = layout.unplaceable.isEmpty ? nil : tooLargeWarning
        currentPlate = min(currentPlate, plates.count)
        changed()
    }

    /// Adds new objects: each goes to the plate where it fits best (the current one first), new plates are created when needed.
    func addObjects(_ new: [ModelObject]) {
        put(new, preferred: currentPlate - 1)
        if let first = new.first, let loc = locate(first.id) { currentPlate = loc.plate + 1 }
    }

    func addImported(_ model: ImportedModel) {
        addObjects(model.objects)
    }

    /// Replaces an object by the pieces of a cut. Pieces that no longer fit next to the others move to other plates.
    func cut(_ objectID: ModelObject.ID, options: CutOptions) throws {
        guard let loc = locate(objectID) else { return }
        rememberForUndo()
        let parts = try MeshCutter.cut(plates[loc.plate][loc.index], options)
        plates[loc.plate].remove(at: loc.index)
        put(parts, preferred: loc.plate)
    }

    func autoSplit(_ objectID: ModelObject.ID) throws {
        try apply(.autoSplit(objectID: objectID))
    }

    func apply(_ action: Recommendation.Action) throws {
        var s = settings
        var list = objects
        try PrintAdvisor.apply(action, settings: &s, objects: &list)
        settings = s
        // Only a change of the models (split, other slot) touches the plate; a setting must not repack it.
        if list.map(\.id) != objects.map(\.id) {
            rearrangePlate(currentPlate - 1, list)
        } else if list.map(\.allTools) != objects.map(\.allTools) {
            plates[currentPlate - 1] = list
            changed(plate: currentPlate)
        } else {
            refreshRecommendations()
        }
    }

    // MARK: Plates

    func addPlate() {
        plates.append([])
        currentPlate = plates.count
    }

    /// Only empty plates can be removed (move or delete the objects first).
    func removePlate(_ plate: Int) {
        guard plates.count > 1, plates.indices.contains(plate - 1), plates[plate - 1].isEmpty else { return }
        plates.remove(at: plate - 1)
        plateStates = Dictionary(uniqueKeysWithValues: plateStates.compactMap { key, value in
            key == plate ? nil : (key > plate ? (key - 1, value) : (key, value))
        })
        for i in plates.indices { for j in plates[i].indices { plates[i][j].plate = i + 1 } }
        currentPlate = min(currentPlate, plates.count)
        changed()
    }

    /// Moves an object to another plate (if it fits there).
    func move(_ objectID: ModelObject.ID, toPlate target: Int) {
        guard let loc = locate(objectID), plates.indices.contains(target - 1), loc.plate != target - 1 else { return }
        var object = plates[loc.plate][loc.index]
        guard let arranged = PlateArranger.arrangeFitting(plates[target - 1] + [object], bedSize: settings.bedSize) else {
            warning = "Das Objekt passt nicht mehr auf Platte \(target)."
            return
        }
        rememberForUndo()
        plates[loc.plate].remove(at: loc.index)
        object.plate = target
        plates[target - 1] = arranged.map { var o = $0; o.plate = target; return o }
        warning = nil
        changed()
    }

    private var tooLargeWarning: String {
        "Ein Teil ist größer als das \(Int(settings.bedSize)) × \(Int(settings.bedSize)) mm Druckbett. Zu große Teile lassen sich über „Teilen“ zerlegen."
    }

    /// Puts objects onto plates (first fit, biggest first) and arranges the plates concerned.
    private func put(_ new: [ModelObject], preferred: Int) {
        // Room between the parts for their brim and skirt.
        let spacing = max(6, settings.brimWidth * 2 + 2)
        let layout = PlateArranger.place(new, into: plates, bedSize: settings.bedSize, preferred: preferred, spacing: spacing)
        plates = layout.plates
        if !layout.unplaceable.isEmpty {
            let target = min(max(preferred, 0), plates.count - 1)
            plates[target] += layout.unplaceable.map { var o = $0; o.plate = target + 1; return o }
            warning = tooLargeWarning
        } else {
            warning = nil
        }
        changed()
    }

    private func rearrangePlate(_ index: Int, _ list: [ModelObject]) {
        plates[index] = []
        put(list, preferred: index)
    }

    func transform(_ objectID: ModelObject.ID, _ t: Transform3D) {
        guard let loc = locate(objectID) else { return }
        var list = plates[loc.plate]
        let center = list[loc.index].boundingBox.center
        let toOrigin = Transform3D.translation(Vec3(-center.x, -center.y, 0))
        list[loc.index] = list[loc.index].transformed(toOrigin.then(t))
        rearrangePlate(loc.plate, list)
    }

    /// Initial layout: the designer's plates of a project file; layouts that fit are kept (recentred),
    /// everything else is packed.
    private func layoutImported() {
        let groups = Dictionary(grouping: imported.objects) { $0.plate ?? 1 }
        var overflow: [ModelObject] = []
        var result: [[ModelObject]] = []
        for key in groups.keys.sorted() {
            let group = groups[key] ?? []
            if !PlateArranger.hasOverlap(group), let centered = PlateArranger.recenter(group, bedSize: settings.bedSize) {
                result.append(centered)
            } else {
                overflow += group
            }
        }
        plates = result.isEmpty ? [[]] : result
        for i in plates.indices { for j in plates[i].indices { plates[i][j].plate = i + 1 } }
        currentPlate = 1
        if !overflow.isEmpty { put(overflow, preferred: 0) } else { warning = nil }
        if imported.hasPaintedColors {
            warning = "Das Modell enthält Farbbemalung. Sie wird nicht übernommen – jedes Objekt wird mit einem Slot gedruckt."
        }
    }

    private func changed(plate: Int? = nil) {
        invalidate(plate: plate)
        refreshRecommendations()
    }

    // MARK: - Advice

    /// Takes over every safe recommendation for the models on the plate (supports, brim, layer height, material tips …).
    /// Calibration prints keep their fixed settings.
    func autoOptimize() {
        guard calibration == nil else { refreshRecommendations(); return }
        // Colours and the model's own profile are chosen first; tuning then works on the final materials.
        guard !needsColorSetup, profileReport == nil else { pendingAutoTune = true; refreshRecommendations(); return }
        pendingAutoTune = false
        let objects = self.objects, settings = self.settings, loaded = loadedTypes, humidity = dryerHumidity, skip = dismissed
        let plate = currentPlate - 1
        autoTuning = true
        Task { [weak self] in
            let result = await Task.detached(priority: .userInitiated) {
                AutoTune.run(objects: objects, settings: settings, loadedTypes: loaded, dryerHumidity: humidity, excluding: skip)
            }.value
            guard let self else { return }
            self.autoTuning = false
            // The user changed something meanwhile: do not overwrite it.
            guard self.settings == settings else { self.refreshRecommendations(); return }
            if result.changed {
                self.settings = result.settings
                // Slots moved by the tuning (empty head → the one with the material), if the plate is still the same.
                if self.plates.indices.contains(plate), self.plates[plate].map(\.id) == result.objects.map(\.id),
                   self.plates[plate].map(\.allTools) != result.objects.map(\.allTools) {
                    for (i, tuned) in result.objects.enumerated() {
                        if self.toolsBeforeAutoTune[tuned.id] == nil { self.toolsBeforeAutoTune[tuned.id] = self.plates[plate][i] }
                        self.plates[plate][i] = self.plates[plate][i].takingTools(of: tuned)
                    }
                    self.changed(plate: plate + 1)
                }
                // Keep the first "before": a second run must not make its own result the undo target.
                if let earlier = self.autoTuned {
                    self.autoTuned = AutoTuneResult(original: earlier.original, settings: result.settings, applied: earlier.applied + result.applied)
                } else {
                    self.autoTuned = result
                }
            }
            self.refreshRecommendations()
        }
    }

    /// Sets a print goal (robust, light, fast …) for the filaments this plate uses. Earlier automatic changes are kept,
    /// but "undo" now starts from here.
    func choose(_ purpose: PrintPurpose, autoTune: Bool) {
        var s = settings
        s.apply(purpose, usedTools: usedTools)
        settings = s
        autoTuned = nil
        if autoTune { autoOptimize() } else { refreshRecommendations() }
    }

    /// Back to the settings before the automatic tuning.
    func undoAutoOptimize() {
        guard let tuned = autoTuned else { return }
        settings = tuned.original
        autoTuned = nil
        for p in plates.indices {
            for i in plates[p].indices {
                if let before = toolsBeforeAutoTune[plates[p][i].id] { plates[p][i] = plates[p][i].takingTools(of: before) }
            }
        }
        toolsBeforeAutoTune = [:]
        invalidate()
        // The tips stay visible, now as suggestions to tap.
        refreshRecommendations()
    }

    func refreshRecommendations() {
        adviceTask?.cancel()
        // Calibration prints must not be changed by recommendations (supports, ironing, …).
        if calibration != nil { recommendations = []; analyzing = false; return }
        let objects = self.objects, settings = self.settings, loaded = loadedTypes, humidity = dryerHumidity
        let sinceLeveling = LevelingLog.hoursSince(printer: settings.printer, plate: settings.plateType)
        analyzing = true
        adviceTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 300_000_000) // debounce
            guard !Task.isCancelled else { return }
            let recs = await Task.detached(priority: .utility) {
                PrintAdvisor.recommendations(objects: objects, settings: settings, loadedTypes: loaded,
                                             dryerHumidity: humidity, hoursSinceLeveling: sinceLeveling)
            }.value
            guard let self, !Task.isCancelled else { return }
            self.recommendations = recs
            self.analyzing = false
        }
    }

    // MARK: - Slicing

    /// Forgets slice results: of one plate, or of all.
    private func invalidate(plate: Int? = nil) {
        if let plate {
            sliceTasks[plate]?.cancel()
            sliceTasks[plate] = nil
            plateStates[plate] = nil
        } else {
            sliceTasks.values.forEach { $0.cancel() }
            sliceTasks = [:]
            plateStates = [:]
            sliceQueue = []
        }
    }

    /// Slices the current plate on the iPhone, or with OrcaSlicer on GitHub when `cloud` is given.
    func slice(cloud: CloudSliceConfig? = nil) {
        slice(plate: currentPlate, cloud: cloud)
    }

    /// Slices every plate that holds objects, one after the other.
    func sliceAll(cloud: CloudSliceConfig? = nil) {
        var queue = filledPlates
        guard let first = queue.first else { return }
        queue.removeFirst()
        sliceQueue = queue
        queueCloud = cloud
        slice(plate: first, cloud: cloud)
    }

    private func finishPlate() {
        guard !sliceQueue.isEmpty else { return }
        let next = sliceQueue.removeFirst()
        slice(plate: next, cloud: queueCloud)
    }

    private func slice(plate: Int, cloud requestedCloud: CloudSliceConfig?) {
        // The cloud OrcaSlicer has no profiles for the Bambu printers yet: always the iPhone's own slicer.
        let cloud = settings.printer.isBambu ? nil : requestedCloud
        // Colour changes at a height and painted surfaces are only known to the built-in slicer.
        let needsLocal = calibration != nil || plates[plate - 1].contains { !$0.colorChanges.isEmpty || !$0.paint.isEmpty }
        if needsLocal, cloud?.isComplete == true {
            warning = "Farbwechsel bei Höhe und bemalte Flächen kennt nur der Slicer auf dem iPhone – dieser Druck wird deshalb nicht in der Cloud geslict."
        }
        if let cloud, cloud.isComplete, !needsLocal {
            sliceInCloud(plate: plate, cloud)
            return
        }
        sliceTasks[plate]?.cancel()
        // The model's temperature steps follow the selected material (a PLA tower printed in PETG).
        let job = SliceJob(name: plateName(plate), objects: plates[plate - 1], settings: settings.adaptingMaterial(of: imported.projectSettings))
        plateStates[plate] = .slicing(phase: "Vorbereiten", fraction: 0)
        let cancelFlag = CancelFlag()
        sliceTasks[plate] = Task { [weak self] in
            let progressHandler: @Sendable (SliceProgress) -> Void = { p in
                Task { @MainActor in
                    guard let self, case .slicing = self.state(ofPlate: plate) else { return }
                    self.plateStates[plate] = .slicing(phase: p.phase, fraction: p.fraction)
                }
            }
            let result = await withTaskCancellationHandler {
                await Task.detached(priority: .userInitiated) { () -> Result<SliceJob.Output, Error> in
                    do {
                        return .success(try job.run(isCancelled: { cancelFlag.isSet }, progress: progressHandler))
                    } catch {
                        return .failure(error)
                    }
                }.value
            } onCancel: {
                cancelFlag.set()
            }
            guard let self, !Task.isCancelled else { return }
            switch result {
            case .success(let output): self.plateStates[plate] = .done(output)
            case .failure(let error as SliceError) where error == .cancelled: self.plateStates[plate] = nil
            case .failure(let error): self.plateStates[plate] = .failed(error.localizedDescription); self.sliceQueue = []
            }
            self.finishPlate()
        }
    }

    private func sliceInCloud(plate: Int, _ config: CloudSliceConfig) {
        sliceTasks[plate]?.cancel()
        let objects = plates[plate - 1], settings = self.settings, name = plateName(plate)
        plateStates[plate] = .slicing(phase: "Cloud-Auftrag vorbereiten …", fraction: 0.02)
        sliceTasks[plate] = Task { [weak self] in
            do {
                let job = try await Task.detached { try OrcaJob(objects: objects, settings: settings, name: name) }.value
                let client = CloudSliceClient(config: config)
                let started = Date()
                let result = try await client.slice(
                    jobID: job.id,
                    files: [("job.json", job.manifest), (OrcaJob.modelFileName, job.model)]
                ) { phase in
                    Task { @MainActor in
                        guard let self, case .slicing = self.state(ofPlate: plate) else { return }
                        // GitHub reports no percentage; show elapsed time on a slowly filling bar.
                        let elapsed = Date().timeIntervalSince(started)
                        self.plateStates[plate] = .slicing(phase: "\(phase.description) \(Int(elapsed)) s", fraction: min(0.95, 0.05 + elapsed / 300))
                    }
                }
                let gcode = String(decoding: result.gcode, as: UTF8.self)
                let parsed = await Task.detached { GCodePreview.parse(gcode) }.value
                var estimate = parsed.estimate
                if let seconds = result.seconds, estimate.seconds == 0 { estimate.seconds = seconds }
                guard let self, !Task.isCancelled else { return }
                self.plateStates[plate] = .done(SliceJob.Output(layers: parsed.layers, gcode: gcode, estimate: estimate,
                                                                engine: "OrcaSlicer (Cloud)"))
                self.finishPlate()
            } catch is CancellationError {
                return
            } catch {
                guard let self, !Task.isCancelled else { return }
                self.plateStates[plate] = .failed(error.localizedDescription)
                self.sliceQueue = []
            }
        }
    }

    func cancelSlicing() {
        sliceQueue = []
        invalidate(plate: currentPlate)
    }

    private func plateName(_ plate: Int) -> String {
        plates.count > 1 ? "\(name)_Platte\(plate)" : name
    }

    /// File name used on the printer.
    var gcodeFileName: String {
        let base = plateName(currentPlate).replacingOccurrences(of: "/", with: "_")
        return "\(base)_\(String(format: "%.2f", settings.layerHeight))mm.gcode"
    }
}

/// Thread-safe cancellation flag shared with the slicer thread.
final class CancelFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false

    var isSet: Bool {
        lock.lock()
        defer { lock.unlock() }
        return value
    }

    func set() {
        lock.lock()
        value = true
        lock.unlock()
    }
}
