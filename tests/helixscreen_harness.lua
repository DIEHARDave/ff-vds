-- Off-device test: runs helixscreen/ff-vds/main.lua against a fake `helix` API.
--
--   lua tests/helixscreen_harness.lua [path to helixscreen/ff-vds/]
--
-- Async calls of the real API return at once here. This proves the Lua runs and
-- what it shows and sends; it proves nothing about the XML or the real timing.

local dir = arg[1] or "helixscreen/ff-vds"

local failures = 0
local function check(cond, msg)
    if cond then
        print("ok   " .. msg)
    else
        failures = failures + 1
        print("FAIL " .. msg)
    end
end

local function new_world(opts)
    opts = opts or {}
    local W = { subjects = {}, handlers = {}, gcodes = {}, toasts = {}, editors = {}, overlays = 0 }

    local function subject(kind)
        return function(name, init)
            local s = { v = init }
            function s:get() return self.v end
            function s:set(v)
                if kind == "int" then assert(math.type(v) == "integer", name .. ": int set to " .. tostring(v)) end
                if kind == "string" then assert(type(v) == "string", name .. ": string set to " .. type(v)) end
                self.v = v
            end
            W.subjects[name] = s
            return s
        end
    end

    helix = {
        log = { debug = function() end, info = function() end, warn = print, error = print },
        subject = { int = subject("int"), string = subject("string") },
        ui = {
            on = function(name, fn) W.handlers[name] = fn end,
            toast = function(msg, sev) table.insert(W.toasts, (sev or "info") .. ": " .. msg) end,
            confirm = function(title, msg, o) W.confirm = { title = title, o = o } end,
            overlay = function(component, attrs)
                W.overlays = W.overlays + 1
                local h = { open = true }
                h.is_open = function() return h.open end
                h.close = function() h.open = false end
                W.page = h
                return h
            end,
            edit_number = function(o) table.insert(W.editors, o) end,
        },
        settings = { get = function() return nil end, on_change = function() end },
        printer = {
            watch = function() end,
            get = function(k)
                if k == "connected" then return true end
                if k == "print_state" then return W.print_state or "standby" end
            end,
        },
        widget = function(id, hooks) W.widget = hooks end,
        -- opts.native: nil = a build without helix.dryer, true/false = what native() answers
        dryer = opts.native ~= nil and {
            native = function(object) W.native_asked = object; return opts.native end,
        } or nil,
        moonraker = {
            query = function(want)
                local st = {}
                st.ff_vds = opts.plugin == false and {} or { connected = false }
                return { jsonrpc = "2.0", id = 1, result = { status = st } }
            end,
            subscribe = function(objects, fn)
                W.subscribed = objects
                W.sub_fn = fn
                return { cancel = function() W.cancelled = true end }
            end,
        },
        gcode = function(script)
            table.insert(W.gcodes, script)
            if opts.gcode_fails then return nil, "Unknown command" end
            return true
        end,
    }
    W.push = function(update, snapshot) W.sub_fn({ ff_vds = update }, snapshot == true) end
    W.get = function(name) return W.subjects["" .. name] and W.subjects[name]:get() end
    W.last_gcode = function() return W.gcodes[#W.gcodes] end
    W.last_toast = function() return W.toasts[#W.toasts] or "" end
    return W
end

local function load_plugin()
    on_unload = nil
    dofile(dir .. "/main.lua")
end

local function chamber(o)
    local ch = {
        state = "idle", drying = false, dehumidifying = false, humidity = 27, temperature = 21,
        remaining_minutes = 0, humidity_mode = false, total_drying_minutes = 150,
        faults = {}, fault_codes = {}, control_state = 0, raw = {},
    }
    for k, v in pairs(o or {}) do ch[k] = v end
    return ch
end

local CONFIG = { A = 50, B = 30, C = true, D = true, E = 50, F = 480, G = 60, H = 480, I = 80, J = 480 }

local function snapshot(o)
    local s = {
        connected = true, bootloader = false, comm_fault = false, error = nil, version = "V1.0.3",
        config = CONFIG, chamber_a = chamber(), chamber_b = chamber({ humidity = 29, total_drying_minutes = 50 }),
        max_temp = 85, max_minutes = 2880,
    }
    for k, v in pairs(o or {}) do s[k] = v end
    return s
end

-- 1. Without ff-vds: no subscription, says so
do
    local W = new_world({ plugin = false })
    load_plugin()
    check(W.sub_fn == nil, "no ff_vds object: no subscription")
    check(W.get("status"):find("not on this printer") ~= nil, "no ff_vds object: status says so")
    check(W.get("tile_a") == "ff-vds not installed", "no ff_vds object: tile says so")
end

-- 2. Idle snapshot (the tester's 2026-12-07 readings)
local W = new_world()
load_plugin()
check(W.sub_fn ~= nil, "subscribes to ff_vds")
local fields = {}
for _, f in ipairs(W.subscribed.ff_vds) do fields[f] = true end
check(fields.chamber_a and fields.chamber_b and fields.config and fields.connected, "subscribes the fields it uses")
W.push(snapshot(), true)
check(W.get("online") == 1, "online")
check(W.get("status") == "VDS connected, firmware V1.0.3", "status line: " .. W.get("status"))
check(W.get("a_temp") == "21°C" and W.get("a_hum") == "27%", "chamber A readings")
check(W.get("b_hum") == "29%", "chamber B humidity")
check(W.get("a_state") == "Idle" and W.get("a_running") == 0 and W.get("a_has_left") == 0, "A idle")
check(W.get("a_total") == "Dried 2:30 in total", "A total: " .. W.get("a_total"))
check(W.get("p1_label") == "PLA 50°C 8 h", "preset 1 label: " .. W.get("p1_label"))
check(W.get("p3_label") == "ABS 80°C 8 h", "preset 3 label")
check(W.get("tile_a") == "A  21°C  27%", "tile A: " .. W.get("tile_a"))
check(W.get("a_auto_label") == "Auto dehumidify: off", "auto label off")

-- 3. Buttons
W.handlers.a_p2()
check(W.last_gcode() == "VDS_DRY CHAMBER=A TEMP=60 MINUTES=480", "PETG preset on A: " .. W.last_gcode())
W.handlers.b_p1()
check(W.last_gcode() == "VDS_DRY CHAMBER=B TEMP=50 MINUTES=480", "PLA preset on B")
W.handlers.b_custom()
check(#W.editors == 1 and W.editors[1].min == 45 and W.editors[1].max == 85, "custom: temperature keypad 45-85")
W.editors[1].on_accept(70)
check(#W.editors == 2 and W.editors[2].unit == "h" and W.editors[2].max == 48, "custom: then hours keypad")
W.editors[2].on_accept(2.5)
check(W.last_gcode() == "VDS_DRY CHAMBER=B TEMP=70 MINUTES=150", "custom: " .. W.last_gcode())
W.handlers.a_auto()
check(W.last_gcode() == "VDS_AUTO_DEHUMIDIFY CHAMBER=A ENABLE=1", "auto on")

-- 4. Drying: time left, stop and pause, finish toast
W.push({ chamber_a = chamber({ state = "drying", drying = true, remaining_minutes = 200, temperature = 48 }) })
check(W.get("a_state") == "Drying" and W.get("a_running") == 1 and W.get("a_drying") == 1, "A drying")
check(W.get("a_has_left") == 1 and W.get("a_left") == "3:20", "A time left: " .. W.get("a_left"))
check(W.get("tile_a") == "A  48°C  27%  3:20 left", "tile A drying: " .. W.get("tile_a"))
check(W.get("b_temp") == "21°C", "B kept from the snapshot (partial update)")
local toasts = #W.toasts
W.push({ chamber_a = chamber({ remaining_minutes = 0 }) })
check(#W.toasts == toasts + 1 and W.last_toast() == "success: VDS chamber A finished drying", "finish toast")

W.push({ chamber_a = chamber({ state = "drying", drying = true, remaining_minutes = 100 }) })
W.handlers.a_stop()
check(W.last_gcode() == "VDS_STOP CHAMBER=A", "stop A")
toasts = #W.toasts
W.push({ chamber_a = chamber() })
check(#W.toasts == toasts, "no finish toast after Stop")

W.push({ chamber_a = chamber({ state = "drying", drying = true, remaining_minutes = 100 }) })
W.handlers.a_pause()
check(W.last_gcode() == "VDS_PAUSE CHAMBER=A", "pause A")
toasts = #W.toasts
W.push({ chamber_a = chamber({ state = "paused", paused = true, remaining_minutes = 98, temperature = 54 }) })
check(#W.toasts == toasts, "no finish toast on pause")
check(W.get("a_state") == "Paused" and W.get("a_running") == 1 and W.get("a_drying") == 0,
    "paused: Stop yes, Pause no")
check(W.get("a_has_left") == 0, "paused: no time left shown")
check(W.get("tile_a") == "A  54°C  27%  Paused", "tile paused: " .. W.get("tile_a"))
W.handlers.a_stop()
W.push({ chamber_a = chamber() })
check(#W.toasts == toasts, "no finish toast after Stop from paused")

-- 5. Auto dehumidify off while running asks first
W.push({ chamber_b = chamber({ state = "dehumidifying", dehumidifying = true, humidity_mode = true }) })
check(W.get("b_auto_label") == "Auto dehumidify: on" and W.get("b_drying") == 0 and W.get("b_running") == 1,
    "B dehumidifying: Stop yes, Pause no")
local n = #W.gcodes
W.handlers.b_auto()
check(#W.gcodes == n and W.confirm ~= nil, "auto off while running: confirm first")
W.confirm.o.on_confirm()
check(W.last_gcode() == "VDS_AUTO_DEHUMIDIFY CHAMBER=B ENABLE=0", "auto off after confirm")

-- 6. Faults
W.push({ chamber_a = chamber({ faults = { "thermistor" }, fault_codes = { "E003" }, temperature = 0 }) })
check(W.get("a_has_fault") == 1 and W.get("a_faults") == "Fault: E003 thermistor", "fault: " .. W.get("a_faults"))
check(W.get("tile_a"):find("Fault") ~= nil, "tile shows the fault")
W.push({ chamber_b = chamber({ state = "drying", drying = true, remaining_minutes = 30 }) })
W.push({ chamber_b = chamber({ faults = { "fan" }, fault_codes = { "E009" } }) })
check(W.last_toast() == "error: VDS chamber B stopped: Fault: E009 fan", "fault stop toast: " .. W.last_toast())

-- 7. Lost connection, then the page
W.push({ connected = false, error = "no reply" })
check(W.get("online") == 0 and W.get("status") == "VDS not connected: no reply", "offline: " .. W.get("status"))
check(W.get("tile_a") == "VDS not connected" and W.get("tile_b") == "", "offline tile")
W.push({ connected = true, bootloader = true })
check(W.get("online") == 0 and W.get("status"):find("bootloader") ~= nil, "bootloader mode")
W.handlers.open()
W.handlers.open()
check(W.overlays == 1, "page opens once")

-- 8. Presets not read yet; lower max_temp clamps; failing gcode toasts
do
    local V = new_world({ gcode_fails = true })
    load_plugin()
    local snap = snapshot({ max_temp = 60 })
    snap.config = nil
    V.push(snap, true)
    check(V.get("p1_label") == "PLA", "no config: plain preset label")
    V.handlers.a_p1()
    check(#V.gcodes == 0 and V.last_toast():find("not read yet") ~= nil, "no config: preset refuses")
    V.handlers.a_custom()
    check(V.editors[1].max == 60, "custom keypad follows max_temp")
    V.handlers.a_stop()
    check(V.last_toast() == "error: Unknown command", "failed gcode: toast")

    -- 9. Unload cancels the subscription (V, below)
    on_unload()
    check(V.cancelled == true, "unload cancels the subscription")
end

-- 10. Find the VDS on a USB port, save it, restart
do
    local F = new_world()
    load_plugin()
    local idle = { state = "idle", id = 0, found = {}, lines = {} }
    F.push(snapshot({ connected = false, error = "no port", probe = idle, port = nil }), true)
    check(F.get("online") == 0, "find: offline")
    F.handlers.find()
    check(F.last_gcode() == "VDS_PORTS PROBE=1", "find: probes")
    check(F.get("finding") == 1, "find: finding")
    F.handlers.find()
    check(F.last_toast():find("Already") ~= nil, "find: one probe at a time")
    F.push({ probe = { state = "running", id = 1, found = {}, lines = {} } })
    check(F.confirm == nil, "find: no dialog while running")
    F.push({ probe = { state = "done", id = 1,
        found = { { port = "/dev/ttyUSB0", version = "V1.0.3" } },
        lines = { "/dev/ttyUSB0  VDS found, firmware V1.0.3", "/dev/ttyACM0  skipped: another program has it open" } } })
    check(F.get("finding") == 0 and F.get("find_text"):find("ttyACM0") ~= nil, "find: result lines shown")
    check(F.confirm ~= nil and F.confirm.o.confirm_text == "Use this port", "find: asks to use the port")
    local ask = F.confirm
    F.confirm = nil
    ask.o.on_confirm()
    check(F.last_gcode() == "VDS_SET_PORT PORT=/dev/ttyUSB0", "find: saves the port")
    check(F.confirm ~= nil and F.confirm.title == "Restart Klipper now?", "find: offers a restart")
    F.confirm.o.on_confirm()
    check(F.last_gcode() == "RESTART", "find: restarts")
    F.push({ restart_needed = true })
    check(F.get("status"):find("restart Klipper") ~= nil, "status mentions the restart")

    -- A second probe that finds nothing, and one during a print
    F.confirm = nil
    F.handlers.find()
    F.push({ probe = { state = "done", id = 2, found = {}, lines = { "/dev/ttyUSB0  no VDS reply" } } })
    check(F.confirm == nil and F.last_toast():find("No VDS answered") ~= nil, "find: nothing found")
    F.print_state = "printing"
    F.handlers.find()
    F.push({ probe = { state = "done", id = 3, found = { { port = "/dev/ttyUSB1", version = "V1.0.3" } }, lines = {} } })
    F.confirm.o.on_confirm()
    check(F.last_toast():find("after the print") ~= nil, "find: no restart during a print")

    -- ff-vds without the probe
    local O = new_world()
    load_plugin()
    O.push(snapshot({ connected = false }), true)
    O.handlers.find()
    check(#O.gcodes == 0 and O.last_toast():find("Update ff%-vds") ~= nil, "find: old ff-vds says update")
end

-- 11. HelixScreen reads ff_vds itself: tile and page point there, Find still works
do
    local N = new_world({ native = true })
    load_plugin()
    check(N.native_asked == "ff_vds", "native: asks about ff_vds")
    N.push(snapshot({ probe = { state = "idle", id = 0, found = {}, lines = {} } }), true)
    check(N.get("tile_a") == "VDS: see the Dryer widget" and N.get("tile_b") == "",
        "native: tile points to the Dryer widget")
    N.handlers.open()
    check(N.overlays == 0 and N.last_toast():find("Dryer widget") ~= nil, "native: open points there too")
    N.handlers.find()
    check(N.last_gcode() == "VDS_PORTS PROBE=1", "native: find still probes")

    local P = new_world({ native = false })
    load_plugin()
    P.push(snapshot(), true)
    check(P.get("tile_a"):find("°C") ~= nil, "not native: tile shows chamber A")
    P.handlers.open()
    check(P.overlays == 1, "not native: open shows the page")

    local Q = new_world()
    load_plugin()
    Q.push(snapshot(), true)
    check(Q.get("tile_a"):find("°C") ~= nil, "no helix.dryer: tile shows chamber A")
end

print(failures == 0 and "ALL PASS" or (failures .. " FAILED"))
os.exit(failures == 0 and 0 or 1)
