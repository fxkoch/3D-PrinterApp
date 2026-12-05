import Foundation

/// Bambu Lab A1 (open bed slinger, optional AMS lite), from the official Bambu Studio / OrcaSlicer machine profile
/// "Bambu Lab A1 0.4 nozzle" (start 20250822, filament change 20250206, end 20231229). Like the P1S the printer starts
/// the file itself (`project_file` over MQTT), reports progress from M73 and takes the AMS slot from `T<n>`.
/// Placeholders are filled in here; the firmware's own switches (`M1002 judge_flag` … `M622`/`M623`: flow calibration,
/// build plate detection) stay in the file and follow the options of the print command. Bed levelling is decided here,
/// as for the P1S.
struct BambuA1Dialect: MachineDialect {
    var toolChangeSeconds: Double { 50 }
    var preparationSeconds: Double { 420 }
    var thumbnailSizes: [(width: Int, height: Int)] { [] }

    func pressureAdvance(_ k: Double) -> String { "M900 K\(fmt5(k)) ; pressure advance" }
    func acceleration(_ a: Int) -> String { "M204 S\(a)" }

    /// First-layer acceleration of "0.20mm Standard @BBL A1".
    static let firstLayerAcceleration = 500
    /// The poop chute at the left (X −48.2) and the wiper next to it.
    private static let shake = ["G1 X-28.5 F30000", "G1 X-48.2 F3000"]

    func header(_ ctx: PrintContext) -> [String] {
        ["; curr_bed_type = \(ctx.settings.plateType.rawValue)", "; nozzle_type = stainless_steel", "; single_extruder_multi_material = 1"]
    }

    /// `outer_wall_volumetric_speed` of the Bambu templates: outer wall speed × line width × layer height, at most the
    /// filament's limit.
    private func outerWallVolumetricSpeed(_ ctx: PrintContext, _ f: Filament) -> Double {
        let s = ctx.settings
        return min(s.outerWallSpeed * s.lineWidth * s.layerHeight, f.maxVolumetricSpeed)
    }

    private func feedrate(_ f: Filament) -> Int { Int(f.maxVolumetricSpeed / 2.4053 * 60) }

    func start(_ ctx: PrintContext) -> [String] {
        let f = ctx.initialFilament
        let s = ctx.settings
        let bed = f.bedTemp(for: s.plateType, firstLayer: true)
        let nozzle = f.firstLayerNozzleTemp
        let slot = ctx.initialTool
        let ovs = outerWallVolumetricSpeed(ctx, f)
        let nd = fmt(s.nozzleDiameter)
        var box = (x: 0.0, y: 0.0, w: s.bedSize, h: s.bedSize)
        if let b = ctx.firstLayerBox {
            box = (max(0, b.min.mmX), max(0, b.min.mmY), min(s.bedSize, b.max.mmX) - max(0, b.min.mmX), min(s.bedSize, b.max.mmY) - max(0, b.min.mmY))
        }
        func speed(_ v: Double) -> String { fmt(v) }
        var lines: [String] = [
            ";===== machine: A1 =========================",
            ";===== date: 20250822 ==================",
            "G392 S0",
            "M9833.2",
            ";===== start to heat heatbead&hotend==========",
            "M1002 gcode_claim_action : 2",
            "M1002 set_filament_type:\(f.type)",
            "M104 S140",
            "M140 S\(bed)",
            ";=====start printer sound ===================",
            "M17",
            "M400 S1",
            "M1006 S1",
            "M1006 A0 B10 L100 C37 D10 M60 E37 F10 N60",
            "M1006 A0 B10 L100 C41 D10 M60 E41 F10 N60",
            "M1006 A0 B10 L100 C44 D10 M60 E44 F10 N60",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N60",
            "M1006 A43 B10 L100 C46 D10 M70 E39 F10 N80",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N80",
            "M1006 A0 B10 L100 C43 D10 M60 E39 F10 N80",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N80",
            "M1006 A0 B10 L100 C41 D10 M80 E41 F10 N80",
            "M1006 A0 B10 L100 C44 D10 M80 E44 F10 N80",
            "M1006 A0 B10 L100 C49 D10 M80 E49 F10 N80",
            "M1006 A0 B10 L100 C0 D10 M80 E0 F10 N80",
            "M1006 A44 B10 L100 C48 D10 M60 E39 F10 N80",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N80",
            "M1006 A0 B10 L100 C44 D10 M80 E39 F10 N80",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N80",
            "M1006 A43 B10 L100 C46 D10 M60 E39 F10 N80",
            "M1006 W",
            "M18",
            ";=====avoid end stop =================",
            "G91",
            "G380 S2 Z40 F1200",
            "G380 S3 Z-15 F1200",
            "G90",
            ";===== reset machine status =================",
            "M204 S6000",
            "M630 S0 P0",
            "G91",
            "M17 Z0.3 ; lower the z-motor current",
            "G90",
            "M17 X0.65 Y1.2 Z0.6 ; reset motor current to default",
            "M960 S5 P1 ; turn on logo lamp",
            "G90",
            "M220 S100 ;Reset Feedrate",
            "M221 S100 ;Reset Flowrate",
            "M73.2   R1.0 ;Reset left time magnitude",
            ";====== cog noise reduction=================",
            "M982.2 S1 ; turn on cog noise reduction",
            "M1002 gcode_claim_action : 13",
            "G28 X",
            "G91",
            "G1 Z5 F1200",
            "G90",
            "G0 X128 F30000",
            "G0 Y254 F3000",
            "G91",
            "G1 Z-5 F1200",
            "M109 S25 H140",
            "M17 E0.3",
            "M83",
            "G1 E10 F1200",
            "G1 E-0.5 F30",
            "M17 D",
            "G28 Z P0 T140; home z with low precision,permit 300deg temperature",
            "M104 S\(nozzle)",
            "M1002 judge_flag build_plate_detect_flag",
            "M622 S1",
            "  G39.4",
            "  G90",
            "  G1 Z5 F1200",
            "M623",
            ";===== prepare print temperature and material ==========",
            "M1002 gcode_claim_action : 24",
            "M400",
            "M211 X0 Y0 Z0 ;turn off soft endstop",
            "M975 S1 ; turn on",
            "G90",
            "G1 X-28.5 F30000",
            "G1 X-48.2 F3000",
            "M620 M ;enable remap",
            "M620 S\(slot)A   ; switch material if AMS exist",
            "    M1002 gcode_claim_action : 4",
            "    M400",
            "    M1002 set_filament_type:UNKNOWN",
            "    M109 S\(nozzle)",
            "    M104 S250",
            "    M400",
            "    T\(slot)",
            "    G1 X-48.2 F3000",
            "    M400",
            "    M620.1 E F\(feedrate(f)) T\(f.nozzleTempMax)",
            "    M109 S250 ;set nozzle to common flush temp",
            "    M106 P1 S0",
            "    G92 E0",
            "    G1 E50 F200",
            "    M400",
            "    M1002 set_filament_type:\(f.type)",
            "M621 S\(slot)A",
            "M109 S\(f.nozzleTempMax) H300",
            "G92 E0",
            "G1 E50 F200 ; lower extrusion speed to avoid clog",
            "M400",
            "M106 P1 S178",
            "G92 E0",
            "G1 E5 F200",
            "M104 S\(nozzle)",
            "G92 E0",
            "G1 E-0.5 F300",
        ] + Array(repeating: Self.shake, count: 3).flatMap { $0 } + [
            "M400",
            "M106 P1 S0",
            ";===== prepare print temperature and material end =====",
            ";===== auto extrude cali start =========================",
            "M975 S1",
            "G90",
            "M83",
            "T1000",
            "G1 X-48.2 Y0 Z10 F10000",
            "M400",
            "M1002 set_filament_type:UNKNOWN",
            "M412 S1 ;  ===turn on  filament runout detection===",
            "M400 P10",
            "M620.3 W1; === turn on filament tangle detection===",
            "M400 S2",
            "M1002 set_filament_type:\(f.type)",
            "M1002 judge_flag extrude_cali_flag",
            "M622 J1",
            "    M1002 gcode_claim_action : 8",
            "    M109 S\(f.nozzleTemp)",
            "    G1 E10 F\(speed(ovs / 2.4 * 60))",
            "    M983 F\(speed(ovs / 2.4)) A0.3 H\(nd); cali dynamic extrusion compensation",
            "    M106 P1 S255",
            "    M400 S5",
            "    G1 X-28.5 F18000",
            "    G1 X-48.2 F3000",
            "    G1 X-28.5 F18000 ;wipe and shake",
            "    G1 X-48.2 F3000",
            "    G1 X-28.5 F12000 ;wipe and shake",
            "    G1 X-48.2 F3000",
            "    M400",
            "    M106 P1 S0",
            "    M1002 judge_last_extrude_cali_success",
            "    M622 J0",
            "        M983 F\(speed(ovs / 2.4)) A0.3 H\(nd); cali dynamic extrusion compensation",
            "        M106 P1 S255",
            "        M400 S5",
            "        G1 X-28.5 F18000",
            "        G1 X-48.2 F3000",
            "        G1 X-28.5 F18000 ;wipe and shake",
            "        G1 X-48.2 F3000",
            "        G1 X-28.5 F12000 ;wipe and shake",
            "        M400",
            "        M106 P1 S0",
            "    M623",
            "    G1 X-48.2 F3000",
            "    M400",
            "    M984 A0.1 E1 S1 F\(speed(ovs / 2.4)) H\(nd)",
            "    M106 P1 S178",
            "    M400 S7",
            "    G1 X-28.5 F18000",
            "    G1 X-48.2 F3000",
            "    G1 X-28.5 F18000 ;wipe and shake",
            "    G1 X-48.2 F3000",
            "    G1 X-28.5 F12000 ;wipe and shake",
            "    G1 X-48.2 F3000",
            "    M400",
            "    M106 P1 S0",
            "M623 ; end of \"draw extrinsic para cali paint\"",
            ";===== auto extrude cali end ========================",
            "M104 S170 ; prepare to wipe nozzle",
            "M106 S255 ; turn on fan",
            ";===== mech mode fast check start =====================",
            "M1002 gcode_claim_action : 3",
            "G1 X128 Y128 F20000",
            "G1 Z5 F1200",
            "M400 P200",
            "M970.3 Q1 A5 K0 O3",
            "M974 Q1 S2 P0",
            "M970.2 Q1 K1 W58 Z0.1",
            "M974 S2",
            "G1 X128 Y128 F20000",
            "G1 Z5 F1200",
            "M400 P200",
            "M970.3 Q0 A10 K0 O1",
            "M974 Q0 S2 P0",
            "M970.2 Q0 K1 W78 Z0.1",
            "M974 S2",
            "M975 S1",
            "G1 F30000",
            "G1 X0 Y5",
            "G28 X ; re-home XY",
            "G1 Z4 F1200",
            ";===== mech mode fast check end =======================",
            ";===== wipe nozzle ===============================",
            "M1002 gcode_claim_action : 14",
            "M975 S1",
            "M106 S255 ; turn on fan (G28 has turn off fan)",
            "M211 S; push soft endstop status",
            "M211 X0 Y0 Z0 ;turn off Z axis endstop",
            ";===== remove waste by touching start =====",
            "M104 S170 ; set temp down to heatbed acceptable",
            "M83",
            "G1 E-1 F500",
            "G90",
            "M83",
            "M109 S170",
            "G0 X108 Y-0.5 F30000",
            "G380 S3 Z-5 F1200",
        ]
        // Touch the bed edge every 2 mm from X110 to X148 (knocks off the oozed filament).
        for x in stride(from: 110, through: 148, by: 2) {
            lines += ["G1 Z2 F1200", "G1 X\(x) F10000", "G380 S3 Z-5 F1200"]
        }
        let circles = Array(repeating: ["G2 I1 J0 X2", "G2 I-0.75 J0 X-1.5"], count: 10).flatMap { $0 }
        var firstCircles = circles
        firstCircles[0] = "G2 I1 J0 X2 Y0 F2000.1"
        lines += [
            "G1 Z5 F30000",
            ";===== remove waste by touching end =====",
            "G1 Z10 F1200",
            "G0 X118 Y261 F30000",
            "G1 Z5 F1200",
            "M109 S\(nozzle - 50)",
            "G28 Z P0 T300; home z with low precision,permit 300deg temperature",
            "G29.2 S0 ; turn off ABL",
            "M104 S140 ; prepare to abl",
            "G0 Z5 F20000",
            "G0 X128 Y261 F20000  ; move to exposed steel surface",
            "G0 Z-1.01 F1200      ; stop the nozzle",
            "G91",
        ] + firstCircles + [
            "G90",
            "G1 Z10 F1200",
            ";===== brush material wipe nozzle =====",
            "G90",
            "G1 Y250 F30000",
            "G1 X55",
            "G1 Z1.300 F1200",
            "G1 Y262.5 F6000",
            "G91",
            "G1 X-35 F30000",
            "G1 Y-0.5", "G1 X45", "G1 Y-0.5", "G1 X-45", "G1 Y-0.5", "G1 X45", "G1 Y-0.5", "G1 X-45", "G1 Y-0.5", "G1 X45",
            "G1 Z5.000 F1200",
            "G90",
            "G1 X30 Y250.000 F30000",
            "G1 Z1.300 F1200",
            "G1 Y262.5 F6000",
            "G91",
            "G1 X35 F30000",
            "G1 Y-0.5", "G1 X-45", "G1 Y-0.5", "G1 X45", "G1 Y-0.5", "G1 X-45", "G1 Y-0.5", "G1 X45", "G1 Y-0.5", "G1 X-45",
            "G1 Z10.000 F1200",
            ";===== brush material wipe nozzle end =====",
            "G90",
            "G1 Y250 F30000",
            "G1 X138",
            "G1 Y261",
            "G0 Z-1.01 F1200      ; stop the nozzle",
            "G91",
        ] + firstCircles + [
            "M109 S140",
            "M106 S255 ; turn on fan (G28 has turn off fan)",
            "M211 R; pop softend status",
            ";===== wipe nozzle end ================================",
            ";===== bed leveling ==================================",
            "G90",
            "G1 Z5 F1200",
            "G1 X0 Y0 F30000",
            "G29.2 S1 ; turn on ABL",
            "M190 S\(bed); ensure bed temp",
            "M109 S140",
            "M106 S0 ; turn off fan , too noisy",
        ]
        if s.enableBedLeveling {
            lines += [
                "M1002 gcode_claim_action : 1",
                "G29 A1 X\(fmt(box.x)) Y\(fmt(box.y)) I\(fmt(box.w)) J\(fmt(box.h))",
                "M400",
                "M500 ; save cali data",
            ]
        } else {
            // Home after wiping instead (the template's "g29_before_print_flag" off branch).
            lines += ["M1002 gcode_claim_action : 13", "G28"]
        }
        let test = [
            "G0 X128 E8  F\(speed(ovs / (24.0 / 20) * 60))",
            "G0 X133 E.3742  F\(speed(ovs / (0.3 * 0.5) / 4 * 60))",
            "G0 X138 E.3742  F\(speed(ovs / (0.3 * 0.5) * 60))",
            "G0 X143 E.3742  F\(speed(ovs / (0.3 * 0.5) / 4 * 60))",
            "G0 X148 E.3742  F\(speed(ovs / (0.3 * 0.5) * 60))",
            "G0 X153 E.3742  F\(speed(ovs / (0.3 * 0.5) / 4 * 60))",
            "G91",
            "G1 X1 Z-0.300",
            "G1 X4",
            "G1 Z1 F1200",
            "G90",
            "M400",
        ]
        // Appended piece by piece: one long `[…] + map + […] + map + […]` expression made the Linux Swift 6.0
        // compiler give up ("unable to type-check this expression in reasonable time", CI 2026-12-05).
        let testIndented: [String] = test.map { "    " + $0 }
        let retryIndented: [String] = test.map { "    " + $0.replacingOccurrences(of: "X128 E8 ", with: "X128 E10 ") }
        lines.append(contentsOf: [
            ";===== bed leveling end ================================",
            "G1 X108.000 Y-0.500 F30000",
            "G1 Z0.300 F1200",
            "M400",
            "G2814 Z0.32",
            "M104 S\(nozzle) ; prepare to print",
            ";===== extrude cali test ===============================",
            "M400",
            "    M900 S",
            "    M900 C",
            "    G90",
            "    M83",
            "    M109 S\(nozzle)",
        ] as [String])
        lines.append(contentsOf: testIndented)
        lines.append(contentsOf: [
            "M900 R",
            "M1002 judge_flag extrude_cali_flag",
            "M622 J1",
            "    G90",
            "    G1 X108.000 Y1.000 F30000",
            "    G91",
            "    G1 Z-0.700 F1200",
            "    G90",
            "    M83",
        ] as [String])
        lines.append(contentsOf: retryIndented)
        lines.append(contentsOf: [
            "M623",
            "G1 Z0.2",
            ";========turn off light and wait extrude temperature =============",
            "M1002 gcode_claim_action : 0",
            "M400",
        ] as [String])
        // The nozzle touched the top of the texture when homing.
        if s.plateType == .texturedPEI { lines.append("G29.1 Z-0.02 ; for Textured PEI Plate") }
        lines += [
            "M960 S1 P0 ; turn off laser",
            "M960 S2 P0 ; turn off laser",
            "M106 S0 ; turn off fan",
            "M106 P2 S0 ; turn off big fan",
            "M106 P3 S0 ; turn off chamber fan",
            "M975 S1 ; turn on mech mode supression",
            "G90",
            "M83",
            "T1000",
            "M211 X0 Y0 Z0 ;turn off soft endstop",
            "M1007 S1 ; turn on mass estimation",
            "G29.4",
        ]
        return lines
    }

    func beforeLayer(_ layer: SlicedLayer, _ ctx: PrintContext) -> [String] {
        let total = max(ctx.layers.count, 1)
        let percent = min(99, Int(Double(layer.index) / Double(total) * 100))
        return ["; layer num/total_layer_count: \(layer.index + 1)/\(total)", "; update layer progress",
                "M73 P\(percent)", "M73 L\(layer.index + 1)", "M991 S0 P\(layer.index) ;notify layer change", "G92 E0"]
    }

    func afterLayer(_ layer: SlicedLayer, _ ctx: PrintContext) -> [String] {
        var lines = [";AFTER_LAYER_CHANGE"]
        if layer.index == 1 {
            let f = ctx.settings.filament(for: layer.islands.first?.tool ?? ctx.initialTool)
            lines.append("M104 S\(f.nozzleTemp)")
            lines.append("M140 S\(f.bedTemp(for: ctx.settings.plateType, firstLayer: false))")
        }
        return lines
    }

    /// The A1's filament change: cut at X267, AMS lite swaps the filament, wipe at the chute. As for the P1S the colour
    /// is purged on the prime tower (flush lengths 0: no extra flush at the chute, only the template's compensation).
    func toolChange(from: Int, to: Int, layer: SlicedLayer, _ ctx: PrintContext) -> [String] {
        let next = ctx.settings.filament(for: to)
        let previous = ctx.settings.filament(for: from)
        let temp = layer.index == 0 ? next.firstLayerNozzleTemp : next.nozzleTemp
        let oldFeed = feedrate(previous)
        let newFeed = feedrate(next)
        let wipe = Array(repeating: ["G1 X-38.2 F18000", "G1 X-48.2 F3000"], count: 4).flatMap { $0 }
        var lines = [
            "M1007 S0 ; turn off mass estimation",
            "G392 S0",
            "M620 S\(to)A",
            "M204 S9000",
            "G1 Z\(fmt(layer.z + 3)) F1200",
            "M400",
            "M106 P1 S0",
            "M106 P2 S0",
        ]
        if previous.nozzleTemp > 142 { lines.append("M104 S\(previous.nozzleTemp)") }
        lines += [
            "G1 X267 F18000",
            "M620.11 S0",
            "M400",
            "M620.1 E F\(oldFeed) T\(previous.nozzleTempMax)",
            "M620.10 A0 F\(oldFeed)",
            "T\(to)",
            "M620.1 E F\(newFeed) T\(next.nozzleTempMax)",
            "M620.10 A1 F\(newFeed) L0 H\(fmt(ctx.settings.nozzleDiameter)) T\(next.nozzleTempMax)",
            "G1 Y128 F9000",
            "M620.11 S0",
            "M400",
            "G92 E0",
            "M628 S0",
            "M629",
            "M400",
            "M106 P1 S60",
            "M109 S\(temp)",
            "G1 E6 F\(newFeed) ;Compensate for filament spillage during waiting temperature",
            "M400",
            "G92 E0",
            "G1 E-2 F1800",
            "M400",
            "M106 P1 S178",
            "M400 S3",
        ] + wipe + [
            "M400",
            "G1 Z\(fmt(layer.z + 3)) F3000",
            "M106 P1 S0",
            "M204 S\(layer.index == 0 ? Self.firstLayerAcceleration : Int(ctx.settings.acceleration))",
            "M622.1 S0",
            "M9833 F\(fmt(outerWallVolumetricSpeed(ctx, next) / 2.4)) A0.3 ; cali dynamic extrusion compensation",
            "M1002 judge_flag filament_need_cali_flag",
            "M622 J1",
            "  G92 E0",
            "  G1 E-2 F1800",
            "  M400",
            "  M106 P1 S178",
            "  M400 S4",
            "  G1 X-38.2 F18000",
            "  G1 X-48.2 F3000",
            "  G1 X-38.2 F18000 ;wipe and shake",
            "  G1 X-48.2 F3000",
            "  G1 X-38.2 F12000 ;wipe and shake",
            "  G1 X-48.2 F3000",
            "  M400",
            "  M106 P1 S0",
            "M623",
            "M621 S\(to)A",
            "G392 S0",
            "M1007 S1",
        ]
        return lines
    }

    func end(_ ctx: PrintContext) -> [String] {
        let maxZ = ctx.layers.last?.z ?? 0
        let top = ctx.settings.maxHeight
        var centerY = ctx.settings.bedSize / 2
        if let b = ctx.firstLayerBox { centerY = (b.min.mmY + b.max.mmY) / 2 }
        var lines = [
            "G392 S0 ;turn off nozzle clog detect",
            "M400 ; wait for buffer to clear",
            "G92 E0 ; zero the extruder",
            "G1 E-0.8 F1800 ; retract",
            "G1 Z\(fmt(min(maxZ + 0.5, top))) F900 ; lower z a little",
            "G1 X0 Y\(fmt(min(max(centerY, 0), ctx.settings.bedSize))) F18000 ; move to safe pos",
            "G1 X-13.0 F3000 ; move to safe pos",
            "M140 S0 ; turn off bed",
            "M106 S0 ; turn off fan",
            "M106 P2 S0 ; turn off remote part cooling fan",
            "M106 P3 S0 ; turn off chamber cooling fan",
            "; pull back filament to AMS",
            "M620 S255",
            "G1 X267 F15000",
            "T255",
            "G1 X-28.5 F18000",
            "G1 X-48.2 F3000",
            "G1 X-28.5 F18000",
            "G1 X-48.2 F3000",
            "M621 S255",
            "M104 S0 ; turn off hotend",
            "M400 ; wait all motion done",
            "M17 S",
            "M17 Z0.4 ; lower z motor current to reduce impact if there is something in the bottom",
        ]
        if maxZ + 100 < top {
            lines += ["G1 Z\(fmt(maxZ + 100)) F600", "G1 Z\(fmt(maxZ + 98))"]
        } else {
            lines += ["G1 Z\(fmt(top)) F600", "G1 Z\(fmt(top))"]
        }
        lines += [
            "M400 P100",
            "M17 R ; restore z current",
            "G90",
            "G1 X-48 Y180 F3600",
            "M220 S100  ; Reset feedrate magnitude",
            "M201.2 K1.0 ; Reset acc magnitude",
            "M73.2   R1.0 ;Reset left time magnitude",
            "M1002 set_gcode_claim_speed_level : 0",
            ";=====printer finish  sound=========",
            "M17",
            "M400 S1",
            "M1006 S1",
            "M1006 A0 B20 L100 C37 D20 M40 E42 F20 N60",
            "M1006 A0 B10 L100 C44 D10 M60 E44 F10 N60",
            "M1006 A0 B10 L100 C46 D10 M80 E46 F10 N80",
            "M1006 A44 B20 L100 C39 D20 M60 E48 F20 N60",
            "M1006 A0 B10 L100 C44 D10 M60 E44 F10 N60",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N60",
            "M1006 A0 B10 L100 C39 D10 M60 E39 F10 N60",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N60",
            "M1006 A0 B10 L100 C44 D10 M60 E44 F10 N60",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N60",
            "M1006 A0 B10 L100 C39 D10 M60 E39 F10 N60",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10 N60",
            "M1006 A0 B10 L100 C48 D10 M60 E44 F10 N80",
            "M1006 A0 B10 L100 C0 D10 M60 E0 F10  N80",
            "M1006 A44 B20 L100 C49 D20 M80 E41 F20 N80",
            "M1006 A0 B20 L100 C0 D20 M60 E0 F20 N80",
            "M1006 A0 B20 L100 C37 D20 M30 E37 F20 N60",
            "M1006 W",
            ";=====printer finish  sound=========",
            "M400",
            "M18 X Y Z",
        ]
        return lines
    }
}
