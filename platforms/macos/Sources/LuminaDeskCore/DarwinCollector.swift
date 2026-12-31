import Foundation
import Darwin
import IOKit

// MARK: - Zero-Dependency Darwin Native Telemetry + Weather Collector

private final class IOHIDThermalReader: @unchecked Sendable {
    private typealias CreateFn = @convention(c) (CFAllocator?) -> OpaquePointer?
    private typealias SetMatchFn = @convention(c) (OpaquePointer, CFDictionary) -> Void
    private typealias CopyServicesFn = @convention(c) (OpaquePointer) -> UnsafeRawPointer?
    private typealias CopyEventFn = @convention(c) (OpaquePointer, Int64, Int32, Int64) -> OpaquePointer?
    private typealias GetFloatFn = @convention(c) (OpaquePointer, Int32) -> Double
    private typealias CopyPropFn = @convention(c) (OpaquePointer, CFString) -> UnsafeRawPointer?

    private let lib: UnsafeMutableRawPointer?
    private let copyEvent: CopyEventFn?
    private let getFloat: GetFloatFn?
    private var client: OpaquePointer?
    private var cachedServices: [AnyObject] = []
    private var lastSampleMono: Double = -100
    private var cachedCelsius: Double?

    init() {
        let h = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_NOW)
        self.lib = h
        if let h,
           let pCreate = dlsym(h, "IOHIDEventSystemClientCreate"),
           let pMatch = dlsym(h, "IOHIDEventSystemClientSetMatching"),
           let pServices = dlsym(h, "IOHIDEventSystemClientCopyServices"),
           let pEvent = dlsym(h, "IOHIDServiceClientCopyEvent"),
           let pFloat = dlsym(h, "IOHIDEventGetFloatValue"),
           let pProp = dlsym(h, "IOHIDServiceClientCopyProperty") {
            let create = unsafeBitCast(pCreate, to: CreateFn.self)
            let setMatch = unsafeBitCast(pMatch, to: SetMatchFn.self)
            let copyServices = unsafeBitCast(pServices, to: CopyServicesFn.self)
            let copyProp = unsafeBitCast(pProp, to: CopyPropFn.self)
            self.copyEvent = unsafeBitCast(pEvent, to: CopyEventFn.self)
            self.getFloat = unsafeBitCast(pFloat, to: GetFloatFn.self)
            if let cli = create(kCFAllocatorDefault) {
                setMatch(cli, ["PrimaryUsagePage": 0xff00, "PrimaryUsage": 5] as CFDictionary)
                self.client = cli
                // Discover & cache die sensors ONCE with balanced CF ownership (zero per-tick leaks or IPC scans).
                if let rawArr = copyServices(cli) {
                    let arr = Unmanaged<CFArray>.fromOpaque(rawArr).takeRetainedValue() as NSArray
                    var tdie: [AnyObject] = []
                    var fallback: [AnyObject] = []
                    for obj in arr {
                        let objRef = obj as AnyObject
                        let svc = OpaquePointer(Unmanaged.passUnretained(objRef).toOpaque())
                        var prodName = ""
                        if let rawProp = copyProp(svc, "Product" as CFString) {
                            let val = Unmanaged<CFTypeRef>.fromOpaque(rawProp).takeRetainedValue()
                            prodName = (val as? String) ?? ""
                        }
                        if prodName.lowercased().contains("tdie") {
                            tdie.append(objRef)
                        } else {
                            fallback.append(objRef)
                        }
                    }
                    // Keep up to 4 evenly-spaced die sensors to cut hidd IPC ~16x with identical accuracy.
                    let chosen = tdie.isEmpty ? fallback : tdie
                    if chosen.count <= 4 {
                        self.cachedServices = chosen
                    } else {
                        let step = Double(chosen.count - 1) / 3.0
                        self.cachedServices = (0..<4).map { chosen[Int((Double($0) * step).rounded())] }
                    }
                }
            }
        } else {
            self.copyEvent = nil
            self.getFloat = nil
            self.client = nil
        }
    }

    deinit {
        cachedServices.removeAll()
        if let client {
            Unmanaged<AnyObject>.fromOpaque(UnsafeRawPointer(client)).release()
        }
        // Intentionally do not dlclose IOKit.framework
        _ = lib
    }

    /// Reads cached Apple Silicon die temperature (throttled to every 3s, 4 sensors max) via sudoless IOHID.
    func readDieCelsius(mono: Double = ProcessInfo.processInfo.systemUptime) -> Double? {
        if mono - lastSampleMono < 3.0 {
            return cachedCelsius
        }
        lastSampleMono = mono
        guard let copyEvent, let getFloat, !cachedServices.isEmpty else {
            return cachedCelsius
        }
        var sum = 0.0
        var count = 0
        for obj in cachedServices {
            let svc = OpaquePointer(Unmanaged.passUnretained(obj).toOpaque())
            // kIOHIDEventTypeTemperature = 15, field = (15 << 16)
            guard let ev = copyEvent(svc, 15, 0, 0) else { continue }
            let val = getFloat(ev, 15 << 16)
            Unmanaged<AnyObject>.fromOpaque(UnsafeRawPointer(ev)).release()
            guard val.isFinite && val > 5.0 && val < 120.0 else { continue }
            sum += val
            count += 1
        }
        if count > 0 {
            cachedCelsius = sum / Double(count)
        }
        return cachedCelsius
    }
}

public final class DarwinCollector: @unchecked Sendable {
    private let lock = NSLock()
    private var prevCPUTicks: [UInt64] = []
    private var prevNetBytes: (iface: String, rx: UInt64, tx: UInt64, ts: Double)?
    private let hidThermal = IOHIDThermalReader()
    private let pCoreCount: Int
    private let eCoreCount: Int

    private var cpuAlert: AlertState
    private var ramAlert: AlertState
    private var tempAlert: AlertState

    private var cachedWeather: TelemetryState.WeatherState?
    private var weatherFetchTask: Task<Void, Never>?
    private var lastWeatherAttempt: Double = 0

    public init(settings: AppSettings) {
        self.cpuAlert = AlertState(settings.alerts.cpu)
        self.ramAlert = AlertState(settings.alerts.ram)
        self.tempAlert = AlertState(settings.alerts.temperature)
        self.pCoreCount = Self.sysctlInt("hw.perflevel0.physicalcpu")
        self.eCoreCount = Self.sysctlInt("hw.perflevel1.physicalcpu")
    }

    private static func sysctlInt(_ name: String) -> Int {
        var v: Int32 = 0
        var sz = MemoryLayout<Int32>.size
        return sysctlbyname(name, &v, &sz, nil, 0) == 0 ? Int(v) : 0
    }

    public func updateSettings(_ settings: AppSettings) {
        lock.lock()
        self.cpuAlert = AlertState(settings.alerts.cpu)
        self.ramAlert = AlertState(settings.alerts.ram)
        self.tempAlert = AlertState(settings.alerts.temperature)
        lock.unlock()
    }

    public func sample(settings: AppSettings, writeToDisk: Bool = true) -> TelemetryState {
        let now = Date().timeIntervalSince1970
        let mono = ProcessInfo.processInfo.systemUptime

        let cpuPct = sampleCPUPercent()
        let ram = sampleRAM()
        let gpu = sampleGPU(totalMem: ram.total ?? 0)
        let net = sampleNetwork(preferredIface: settings.network.interface, mono: mono)
        let battery = sampleBattery()
        let temp = sampleThermalAndDieTemp(systemPowerW: battery?.systemWatts)

        lock.lock()
        let aCPU = cpuAlert.update(value: cpuPct, now: mono)
        var aRAM = ramAlert.update(value: ram.percent, now: mono)
        // Escalate memory alert if macOS reports real kernel memory pressure (2=warn, 4=critical)
        if let p = ram.pressureLevel {
            if p >= 4 {
                aRAM = "critical"
            } else if p >= 2 && aRAM != "critical" {
                aRAM = "warning"
            }
        }
        let aTemp = tempAlert.update(value: temp.celsius, now: mono)
        let weather = cachedWeather
        let shouldFetchWeather = settings.weather.enabled
            && weatherFetchTask == nil
            && (now - lastWeatherAttempt) >= max(60.0, settings.weather.refreshSeconds)
        if shouldFetchWeather {
            lastWeatherAttempt = now
            let cfg = settings.weather
            weatherFetchTask = Task { [weak self] in
                let w = await Self.fetchWeather(cfg: cfg)
                guard let self else { return }
                self.finishWeatherFetch(w)
            }
        }
        lock.unlock()

        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.dateFormat = "EEEE, dd MMMM yyyy"

        let state = TelemetryState(
            updatedAt: now,
            cpu: cpuPct,
            gpu: gpu,
            ram: ram,
            temperature: temp,
            network: net,
            alerts: .init(cpu: aCPU, ram: aRAM, temperature: aTemp),
            battery: battery,
            telemetrySource: temp.source,
            weather: weather,
            clock: .init(date: df.string(from: Date()))
        )

        if writeToDisk {
            try? LuminaPaths.atomicWriteJSON(state, to: LuminaPaths.stateJSONURL())
        }
        return state
    }

    private func finishWeatherFetch(_ w: TelemetryState.WeatherState?) {
        lock.lock()
        if let w { self.cachedWeather = w }
        self.weatherFetchTask = nil
        lock.unlock()
    }

    // MARK: - CPU % via host_processor_info

    public func sampleCPUPercent() -> Double? {
        var numCPUs: natural_t = 0
        var cpuInfo: processor_info_array_t?
        var numCPUInfo: mach_msg_type_number_t = 0
        let kr = host_processor_info(
            mach_host_self(),
            PROCESSOR_CPU_LOAD_INFO,
            &numCPUs,
            &cpuInfo,
            &numCPUInfo
        )
        guard kr == KERN_SUCCESS, let info = cpuInfo else { return nil }
        defer {
            let size = vm_size_t(numCPUInfo) * vm_size_t(MemoryLayout<integer_t>.stride)
            vm_deallocate(mach_task_self_, vm_address_t(bitPattern: info), size)
        }

        let count = Int(numCPUs)
        var userSum: UInt64 = 0, sysSum: UInt64 = 0, idleSum: UInt64 = 0, niceSum: UInt64 = 0
        for i in 0..<count {
            let base = i * Int(CPU_STATE_MAX)
            userSum += UInt64(UInt32(bitPattern: info[base + Int(CPU_STATE_USER)]))
            sysSum  += UInt64(UInt32(bitPattern: info[base + Int(CPU_STATE_SYSTEM)]))
            idleSum += UInt64(UInt32(bitPattern: info[base + Int(CPU_STATE_IDLE)]))
            niceSum += UInt64(UInt32(bitPattern: info[base + Int(CPU_STATE_NICE)]))
        }
        let cur = [userSum, sysSum, idleSum, niceSum]
        lock.lock()
        let prev = prevCPUTicks
        prevCPUTicks = cur
        lock.unlock()

        guard prev.count == 4 else { return nil }
        let dUser = cur[0] &- prev[0]
        let dSys  = cur[1] &- prev[1]
        let dIdle = cur[2] &- prev[2]
        let dNice = cur[3] &- prev[3]
        let total = dUser &+ dSys &+ dIdle &+ dNice
        guard total > 0 else { return nil }
        let busy = dUser &+ dSys &+ dNice
        return min(100.0, max(0.0, (Double(busy) / Double(total)) * 100.0))
    }

    // MARK: - Unified Memory, Pressure & Swap via host_statistics64 + sysctl

    public func sampleRAM() -> TelemetryState.RAMState {
        let total = Int64(ProcessInfo.processInfo.physicalMemory)
        var pageSize: vm_size_t = 0
        host_page_size(mach_host_self(), &pageSize)
        var stats = vm_statistics64()
        var count = mach_msg_type_number_t(MemoryLayout<vm_statistics64>.size / MemoryLayout<integer_t>.size)
        let kr = withUnsafeMutablePointer(to: &stats) { ptr in
            ptr.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { intPtr in
                host_statistics64(mach_host_self(), HOST_VM_INFO64, intPtr, &count)
            }
        }

        // Kernel memory pressure: 1 = normal, 2 = warning, 4 = critical
        let rawPressure = Self.sysctlInt("kern.memorystatus_vm_pressure_level")
        let pressureLevel: Int? = (rawPressure > 0) ? rawPressure : nil

        // Swap usage
        var swap = xsw_usage()
        var swapSize = MemoryLayout<xsw_usage>.size
        let swapOK = sysctlbyname("vm.swapusage", &swap, &swapSize, nil, 0) == 0
        let swapUsed: Int64? = swapOK ? Int64(swap.xsu_used) : nil
        let swapTotal: Int64? = swapOK ? Int64(swap.xsu_total) : nil

        guard kr == KERN_SUCCESS, total > 0 else {
            return .init(
                used: nil,
                total: total > 0 ? total : nil,
                percent: nil,
                pressureLevel: pressureLevel,
                swapUsed: swapUsed,
                swapTotal: swapTotal
            )
        }
        let active = UInt64(stats.active_count)
        let wired = UInt64(stats.wire_count)
        let compressed = UInt64(stats.compressor_page_count)
        let used = Int64((active + wired + compressed) * UInt64(pageSize))
        let pct = min(100.0, max(0.0, (Double(used) / Double(total)) * 100.0))
        return .init(
            used: used,
            total: total,
            percent: pct,
            pressureLevel: pressureLevel,
            swapUsed: swapUsed,
            swapTotal: swapTotal
        )
    }

    // MARK: - Apple Silicon / Mac GPU via IOKit IOAccelerator (Zero sudo)

    public func sampleGPU(totalMem: Int64) -> TelemetryState.GPUState {
        var iterator: io_iterator_t = 0
        let kr = IOServiceGetMatchingServices(kIOMainPortDefault, IOServiceMatching("IOAccelerator"), &iterator)
        guard kr == KERN_SUCCESS else { return .init() }
        defer { IOObjectRelease(iterator) }

        var bestPct: Double?
        var bestMem: Int64?
        var bestTemp: Double?

        var service = IOIteratorNext(iterator)
        while service != 0 {
            defer {
                IOObjectRelease(service)
                service = IOIteratorNext(iterator)
            }
            var propsRef: Unmanaged<CFMutableDictionary>?
            guard IORegistryEntryCreateCFProperties(service, &propsRef, kCFAllocatorDefault, 0) == KERN_SUCCESS,
                  let props = propsRef?.takeRetainedValue() as? [String: Any],
                  let perf = props["PerformanceStatistics"] as? [String: Any] else {
                continue
            }
            if let util = (perf["Device Utilization %"] as? NSNumber)?.doubleValue
                ?? (perf["Renderer Utilization %"] as? NSNumber)?.doubleValue {
                bestPct = max(bestPct ?? 0, util)
            }
            if let mem = (perf["In use system memory"] as? NSNumber)?.int64Value
                ?? (perf["vramUsedBytes"] as? NSNumber)?.int64Value {
                bestMem = max(bestMem ?? 0, mem)
            }
            if let t = (perf["Temperature(C)"] as? NSNumber)?.doubleValue, t > 5 && t < 120 {
                bestTemp = t
            }
        }

        let vramTotal = totalMem > 0 ? totalMem : nil
        let vramPct: Double?
        if let u = bestMem, let tot = vramTotal, tot > 0 {
            vramPct = min(100.0, max(0.0, (Double(u) / Double(tot)) * 100.0))
        } else {
            vramPct = nil
        }
        return .init(percent: bestPct, celsius: bestTemp, vramUsed: bestMem, vramTotal: vramTotal, vramPercent: vramPct)
    }

    // MARK: - Thermal State, Sudoless Die Temperature (IOHID) & P/E Core Info

    public func sampleThermalAndDieTemp(systemPowerW: Double?) -> TelemetryState.TemperatureState {
        let label: String
        switch ProcessInfo.processInfo.thermalState {
        case .nominal:  label = "Nominal"
        case .fair:     label = "Fair"
        case .serious:  label = "Serious"
        case .critical: label = "Critical"
        @unknown default: label = "SoC"
        }

        let dieTemp = hidThermal.readDieCelsius()
        let source = (dieTemp != nil) ? "native_iohid" : "thermal_state"

        var hz: UInt64 = 0
        var size = MemoryLayout<UInt64>.size
        let clockGHz: Double?
        if sysctlbyname("hw.cpufrequency_max", &hz, &size, nil, 0) == 0 && hz > 0 {
            clockGHz = Double(hz) / 1_000_000_000.0
        } else {
            clockGHz = nil
        }

        return .init(
            celsius: dieTemp,
            label: label,
            source: source,
            clockGHz: clockGHz,
            pCoreCount: pCoreCount > 0 ? pCoreCount : nil,
            eCoreCount: eCoreCount > 0 ? eCoreCount : nil,
            systemPowerW: systemPowerW
        )
    }

    // MARK: - Battery, Health & System Power via Public IOKit AppleSmartBattery

    public func sampleBattery() -> TelemetryState.BatteryState? {
        let svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSmartBattery"))
        guard svc != 0 else { return nil }
        defer { IOObjectRelease(svc) }

        var propsRef: Unmanaged<CFMutableDictionary>?
        guard IORegistryEntryCreateCFProperties(svc, &propsRef, kCFAllocatorDefault, 0) == KERN_SUCCESS,
              let props = propsRef?.takeRetainedValue() as? [String: Any] else {
            return nil
        }

        let battData = props["BatteryData"] as? [String: Any]
        let curCap = (battData?["CurrentCapacity"] as? NSNumber)?.doubleValue
            ?? (props["CurrentCapacity"] as? NSNumber)?.doubleValue
        let nomCap = (battData?["NominalChargeCapacity"] as? NSNumber)?.doubleValue ?? 0
        let desCap = (battData?["DesignCapacity"] as? NSNumber)?.doubleValue ?? 0
        let healthPct: Double? = (desCap > 0 && nomCap > 0) ? min(100.0, (nomCap * 100.0) / desCap) : nil
        let cycles = (props["CycleCount"] as? NSNumber)?.intValue
        let ext = (props["ExternalConnected"] as? Bool) ?? false
        let chargingInt = (props["ChargerData"] as? [String: Any])?["IsCharging"] as? Int
        let charging = (chargingInt == 1) || ((props["IsCharging"] as? Bool) ?? false)

        // SystemLoad in mW from PowerTelemetryData; fallback to |InstantAmperage * Voltage|
        var sysWatts: Double?
        if let ptd = props["PowerTelemetryData"] as? [String: Any],
           let loadMW = (ptd["SystemLoad"] as? NSNumber)?.doubleValue,
           loadMW > 0 && loadMW < 500_000 {
            sysWatts = loadMW / 1000.0
        } else if let voltMV = (props["Voltage"] as? NSNumber)?.doubleValue,
                  let ampNum = props["InstantAmperage"] as? NSNumber {
            let ampMA = Double(abs(ampNum.int64Value))
            let w = (voltMV * ampMA) / 1_000_000.0
            if w > 0.1 && w < 300.0 {
                sysWatts = w
            }
        }

        return .init(
            present: true,
            percent: curCap.map { min(100.0, max(0.0, $0)) },
            charging: charging,
            externalPower: ext,
            healthPercent: healthPct,
            cycleCount: cycles,
            systemWatts: sysWatts
        )
    }

    // MARK: - Network RX/TX via getifaddrs

    public func sampleNetwork(preferredIface: String, mono: Double) -> TelemetryState.NetworkState {
        var ifaddrPtr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddrPtr) == 0, let first = ifaddrPtr else {
            return .init(interfaceName: "--", up: false)
        }
        defer { freeifaddrs(ifaddrPtr) }

        var chosen: (name: String, rx: UInt64, tx: UInt64, up: Bool)?
        var cur: UnsafeMutablePointer<ifaddrs>? = first
        while let ptr = cur {
            let ifa = ptr.pointee
            cur = ifa.ifa_next
            guard let addr = ifa.ifa_addr, addr.pointee.sa_family == UInt8(AF_LINK),
                  let namePtr = ifa.ifa_name else { continue }
            let name = String(cString: namePtr)
            if name.hasPrefix("lo") || name.hasPrefix("gif") || name.hasPrefix("stf") || name.hasPrefix("awdl") || name.hasPrefix("llw") {
                continue
            }
            let flags = Int32(ifa.ifa_flags)
            let isUp = (flags & IFF_UP) != 0 && (flags & IFF_RUNNING) != 0
            guard let rawData = ifa.ifa_data else { continue }
            let ifData = rawData.assumingMemoryBound(to: if_data.self).pointee
            let rx = UInt64(ifData.ifi_ibytes)
            let tx = UInt64(ifData.ifi_obytes)

            if preferredIface != "auto" && name == preferredIface {
                chosen = (name, rx, tx, isUp)
                break
            }
            if isUp && (chosen == nil || (rx + tx) > (chosen!.rx + chosen!.tx)) {
                chosen = (name, rx, tx, isUp)
            }
        }

        guard let c = chosen else {
            return .init(interfaceName: "--", up: false)
        }

        lock.lock()
        let prev = prevNetBytes
        prevNetBytes = (c.name, c.rx, c.tx, mono)
        lock.unlock()

        if let prev, prev.iface == c.name, mono > prev.ts + 0.05, c.rx >= prev.rx, c.tx >= prev.tx {
            let dt = mono - prev.ts
            return .init(
                interfaceName: c.name,
                up: c.up,
                rx: Double(c.rx - prev.rx) / dt,
                tx: Double(c.tx - prev.tx) / dt
            )
        }
        return .init(interfaceName: c.name, up: c.up, rx: 0, tx: 0)
    }

    // MARK: - Weather & Air Quality (CWA + MOENV via config/api_keys.json, Open-Meteo Fallback)

    private struct APIKeys: Decodable {
        let cwaApiKey: String?
        let cwaStation: String?
        let cwaAutoStation: String?
        let cwaUvStation: String?
        let cwaTown: String?
        let moenvApiKey: String?
        let moenvStation: String?

        enum CodingKeys: String, CodingKey {
            case cwaApiKey = "cwa_api_key"
            case cwaStation = "cwa_station"
            case cwaAutoStation = "cwa_auto_station"
            case cwaUvStation = "cwa_uv_station"
            case cwaTown = "cwa_town"
            case moenvApiKey = "moenv_api_key"
            case moenvStation = "moenv_station"
        }
    }

    private static func loadAPIKeys() -> APIKeys? {
        let url = LuminaPaths.apiKeysURL()
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(APIKeys.self, from: data)
    }

    private static func cwaFloat(_ raw: Any?) -> Double? {
        let d: Double?
        if let v = raw as? Double { d = v }
        else if let v = raw as? Int { d = Double(v) }
        else if let s = raw as? String { d = Double(s.trimmingCharacters(in: .whitespaces)) }
        else { d = nil }
        guard let val = d, val > -90, val.isFinite else { return nil }
        return val
    }

    private static func fetchWeather(cfg: AppSettings.WeatherConfig) async -> TelemetryState.WeatherState? {
        let keys = loadAPIKeys()
        var weather: TelemetryState.WeatherState?
        if let k = keys, let cwaKey = k.cwaApiKey, !cwaKey.isEmpty {
            weather = await fetchCWAWeather(keys: k, apiKey: cwaKey)
        }
        let om = await fetchOpenMeteo(cfg: cfg, includeAQ: false)
        if var w = weather {
            if let om {
                if w.sunrise == nil { w.sunrise = om.sunrise }
                if w.sunset == nil { w.sunset = om.sunset }
                if w.uvIndex == nil { w.uvIndex = om.uvIndex }
                if w.rainProb == nil { w.rainProb = om.rainProb }
                if w.description == nil || w.description?.isEmpty == true { w.description = om.description }
            }
            weather = w
        } else {
            weather = om
        }

        if var w = weather {
            if let k = keys, let moenvKey = k.moenvApiKey, !moenvKey.isEmpty,
               let site = k.moenvStation, !site.isEmpty,
               let (aqi, pm25) = await fetchMOENVAQI(apiKey: moenvKey, site: site) {
                w.aqi = aqi
                w.pm25 = pm25
            } else {
                let (aqi, pm25) = await fetchOpenMeteoAQ(cfg: cfg)
                w.aqi = aqi
                w.pm25 = pm25
            }
            return w
        }
        return nil
    }

    private static func fetchCWAWeather(keys: APIKeys, apiKey: String) async -> TelemetryState.WeatherState? {
        guard let autoStation = keys.cwaAutoStation, !autoStation.isEmpty else { return nil }
        let uvStation = (keys.cwaUvStation?.isEmpty == false) ? keys.cwaUvStation : keys.cwaStation
        let townName = keys.cwaTown

        var obsComp = URLComponents(string: "https://opendata.cwa.gov.tw/api/v1/rest/datastore/O-A0001-001")!
        obsComp.queryItems = [
            URLQueryItem(name: "Authorization", value: apiKey),
            URLQueryItem(name: "StationName", value: autoStation),
        ]
        guard let obsURL = obsComp.url else { return nil }
        var obsReq = URLRequest(url: obsURL, timeoutInterval: 10)
        obsReq.setValue("LuminaDesk/1.0", forHTTPHeaderField: "User-Agent")
        guard let (obsData, obsResp) = try? await URLSession.shared.data(for: obsReq),
              (obsResp as? HTTPURLResponse)?.statusCode == 200,
              let json = try? JSONSerialization.jsonObject(with: obsData) as? [String: Any],
              let records = json["records"] as? [String: Any],
              let stations = records["Station"] as? [[String: Any]],
              let st = stations.first,
              let we = st["WeatherElement"] as? [String: Any],
              let temp = cwaFloat(we["AirTemperature"]),
              let hum = cwaFloat(we["RelativeHumidity"]) else {
            return nil
        }

        let windMS = cwaFloat(we["WindSpeed"]) ?? 0
        let windDir = cwaFloat(we["WindDirection"]) ?? 0
        let rainMM = cwaFloat((we["Now"] as? [String: Any])?["Precipitation"]) ?? 0
        let descRaw = (we["Weather"] as? String ?? "").trimmingCharacters(in: .whitespaces)
        var desc = (descRaw.isEmpty || descRaw == "-99" || descRaw == "-998") ? "" : descRaw

        let dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
        var w = TelemetryState.WeatherState()
        w.fetchedAt = Date().timeIntervalSince1970
        w.temperature = temp
        w.feels = temp
        w.humidity = hum
        w.rain = rainMM
        w.wind = (windMS * 3.6 * 10.0).rounded() / 10.0
        w.direction = dirs[Int(((windDir + 22.5) / 45.0).rounded(.down)) % 8]

        // UV index from manned station O-A0003-001
        if let uvStation, !uvStation.isEmpty {
            var uvComp = URLComponents(string: "https://opendata.cwa.gov.tw/api/v1/rest/datastore/O-A0003-001")!
            uvComp.queryItems = [
                URLQueryItem(name: "Authorization", value: apiKey),
                URLQueryItem(name: "StationName", value: uvStation),
            ]
            if let uvURL = uvComp.url {
                var req = URLRequest(url: uvURL, timeoutInterval: 10)
                req.setValue("LuminaDesk/1.0", forHTTPHeaderField: "User-Agent")
                if let (data, resp) = try? await URLSession.shared.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                   let rec = j["records"] as? [String: Any],
                   let sts = rec["Station"] as? [[String: Any]],
                   let uvWe = sts.first?["WeatherElement"] as? [String: Any] {
                    w.uvIndex = cwaFloat(uvWe["UVIndex"])
                    if desc.isEmpty {
                        let fb = (uvWe["Weather"] as? String ?? "").trimmingCharacters(in: .whitespaces)
                        if !fb.isEmpty && fb != "-99" && fb != "-998" { desc = fb }
                    }
                }
            }
        }

        // 3-hour rain prob & apparent temp from F-D0047-061
        if let townName, !townName.isEmpty {
            var fcComp = URLComponents(string: "https://opendata.cwa.gov.tw/api/v1/rest/datastore/F-D0047-061")!
            fcComp.queryItems = [
                URLQueryItem(name: "Authorization", value: apiKey),
                URLQueryItem(name: "LocationName", value: townName),
            ]
            if let fcURL = fcComp.url {
                var req = URLRequest(url: fcURL, timeoutInterval: 10)
                req.setValue("LuminaDesk/1.0", forHTTPHeaderField: "User-Agent")
                if let (data, resp) = try? await URLSession.shared.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200,
                   let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                   let rec = j["records"] as? [String: Any],
                   let locsArr = rec["Locations"] as? [[String: Any]],
                   let locList = locsArr.first?["Location"] as? [[String: Any]],
                   let elems = locList.first?["WeatherElement"] as? [[String: Any]] {
                    for el in elems {
                        let name = el["ElementName"] as? String ?? ""
                        guard let times = el["Time"] as? [[String: Any]],
                              let evs = times.first?["ElementValue"] as? [[String: Any]],
                              let ev = evs.first else { continue }
                        if name == "3小時降雨機率", let p = cwaFloat(ev["ProbabilityOfPrecipitation"]) {
                            w.rainProb = Int(p.rounded())
                        } else if name == "體感溫度", let ap = cwaFloat(ev["ApparentTemperature"]) {
                            w.feels = ap
                        } else if name == "天氣現象", desc.isEmpty {
                            let fcDesc = (ev["Weather"] as? String ?? "").trimmingCharacters(in: .whitespaces)
                            if !fcDesc.isEmpty { desc = fcDesc }
                        }
                    }
                }
            }
        }

        w.description = translateCWADescription(desc)
        return w
    }

    private static func translateCWADescription(_ raw: String) -> String? {
        let s = raw.trimmingCharacters(in: .whitespaces)
        if s.isEmpty { return nil }
        let map: [(String, String)] = [
            ("雷雨", "Thunderstorm"),
            ("大雨", "Heavy Rain"),
            ("陣雨", "Rain Showers"),
            ("有雨", "Rain"),
            ("陰", "Overcast"),
            ("多雲", "Partly Cloudy"),
            ("晴", "Clear"),
            ("霧", "Fog"),
        ]
        for (zh, en) in map where s.contains(zh) {
            return en
        }
        return s
    }

    private static func fetchMOENVAQI(apiKey: String, site: String) async -> (Double?, Double?)? {
        var ac = URLComponents(string: "https://data.moenv.gov.tw/api/v2/aqx_p_432")!
        ac.queryItems = [
            URLQueryItem(name: "api_key", value: apiKey),
            URLQueryItem(name: "language", value: "zh"),
            URLQueryItem(name: "limit", value: "100"),
        ]
        guard let url = ac.url else { return nil }
        var req = URLRequest(url: url, timeoutInterval: 10)
        req.setValue("LuminaDesk/1.0", forHTTPHeaderField: "User-Agent")
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let raw = try? JSONSerialization.jsonObject(with: data) else {
            return nil
        }
        let records: [[String: Any]]
        if let arr = raw as? [[String: Any]] { records = arr }
        else if let dict = raw as? [String: Any], let arr = dict["records"] as? [[String: Any]] { records = arr }
        else { return nil }
        for rec in records where (rec["sitename"] as? String) == site {
            return (cwaFloat(rec["aqi"]), cwaFloat(rec["pm2.5"]))
        }
        return nil
    }

    private static func fetchOpenMeteoAQ(cfg: AppSettings.WeatherConfig) async -> (Double?, Double?) {
        var ac = URLComponents(string: "https://air-quality-api.open-meteo.com/v1/air-quality")!
        ac.queryItems = [
            URLQueryItem(name: "latitude", value: String(format: "%.4f", cfg.latitude)),
            URLQueryItem(name: "longitude", value: String(format: "%.4f", cfg.longitude)),
            URLQueryItem(name: "current", value: "us_aqi,pm2_5"),
        ]
        if let aURL = ac.url,
           let (aData, aResp) = try? await URLSession.shared.data(from: aURL),
           (aResp as? HTTPURLResponse)?.statusCode == 200,
           let aJson = try? JSONSerialization.jsonObject(with: aData) as? [String: Any],
           let aCur = aJson["current"] as? [String: Any] {
            return (aCur["us_aqi"] as? Double, aCur["pm2_5"] as? Double)
        }
        return (nil, nil)
    }

    private static func fetchOpenMeteo(cfg: AppSettings.WeatherConfig, includeAQ: Bool = true) async -> TelemetryState.WeatherState? {
        var wc = URLComponents(string: "https://api.open-meteo.com/v1/forecast")!
        wc.queryItems = [
            URLQueryItem(name: "latitude", value: String(format: "%.4f", cfg.latitude)),
            URLQueryItem(name: "longitude", value: String(format: "%.4f", cfg.longitude)),
            URLQueryItem(name: "current", value: "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,wind_direction_10m"),
            URLQueryItem(name: "hourly", value: "precipitation_probability,uv_index"),
            URLQueryItem(name: "daily", value: "sunrise,sunset"),
            URLQueryItem(name: "timezone", value: "auto"),
            URLQueryItem(name: "forecast_days", value: "1"),
        ]
        if !cfg.model.isEmpty && cfg.model != "auto" {
            wc.queryItems?.append(URLQueryItem(name: "models", value: cfg.model))
        }
        guard let wURL = wc.url,
              let (wData, wResp) = try? await URLSession.shared.data(from: wURL),
              (wResp as? HTTPURLResponse)?.statusCode == 200,
              let json = try? JSONSerialization.jsonObject(with: wData) as? [String: Any],
              let cur = json["current"] as? [String: Any] else {
            return nil
        }

        var w = TelemetryState.WeatherState()
        w.fetchedAt = Date().timeIntervalSince1970
        w.temperature = cur["temperature_2m"] as? Double
        w.feels = cur["apparent_temperature"] as? Double
        w.humidity = cur["relative_humidity_2m"] as? Double
        w.rain = cur["precipitation"] as? Double
        w.wind = cur["wind_speed_10m"] as? Double
        if let deg = cur["wind_direction_10m"] as? Double {
            let dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
            w.direction = dirs[Int(((deg + 22.5) / 45.0).rounded(.down)) % 8]
        }
        if let code = cur["weather_code"] as? Int {
            w.description = wmoDescription(code)
        }
        if let daily = json["daily"] as? [String: Any] {
            if let sr = (daily["sunrise"] as? [String])?.first, let t = sr.split(separator: "T").last {
                w.sunrise = String(t.prefix(5))
            }
            if let ss = (daily["sunset"] as? [String])?.first, let t = ss.split(separator: "T").last {
                w.sunset = String(t.prefix(5))
            }
        }
        let hour = Calendar.current.component(.hour, from: Date())
        if let hourly = json["hourly"] as? [String: Any] {
            if let probs = hourly["precipitation_probability"] as? [Int], hour < probs.count {
                w.rainProb = probs[hour]
            }
            if let uvs = hourly["uv_index"] as? [Double], hour < uvs.count {
                w.uvIndex = uvs[hour]
            }
        }

        if includeAQ {
            let (aqi, pm25) = await fetchOpenMeteoAQ(cfg: cfg)
            w.aqi = aqi
            w.pm25 = pm25
        }

        return w
    }

    private static func wmoDescription(_ code: Int) -> String {
        switch code {
        case 0: return "Clear Sky"
        case 1: return "Mainly Clear"
        case 2: return "Partly Cloudy"
        case 3: return "Overcast"
        case 45, 48: return "Fog"
        case 51, 53, 55: return "Drizzle"
        case 56, 57: return "Freezing Drizzle"
        case 61, 63, 65: return "Rain"
        case 66, 67: return "Freezing Rain"
        case 71, 73, 75, 77: return "Snow"
        case 80, 81, 82: return "Rain Showers"
        case 85, 86: return "Snow Showers"
        case 95: return "Thunderstorm"
        case 96, 99: return "Severe Thunderstorm"
        default: return "Fair"
        }
    }
}
