-- VDS Dryer for HelixScreen: the Flashforge VDS filament dryer on the
-- printer screen, through ff-vds ([ff_vds] in Klipper).
--
-- A home tile shows both chambers; tapping it opens a page per chamber with
-- temperature, humidity, state, time left and faults, and buttons to dry
-- with the VDS's own PLA / PETG / ABS presets or a custom temperature and
-- time, pause, stop, and turn auto-dehumidify on or off. Every button runs
-- one of ff-vds's VDS_* G-code commands, so the plugin needs only the gcode
-- permission; the readings come from the ff_vds status object.
--
-- HelixScreen 1.2 and later read ff_vds themselves and show the VDS in their
-- own Dryer screens. There the tile and page step aside and point to those, so
-- the VDS isn't shown twice; "Find the VDS" still works, since port setup
-- stays with ff-vds.

local OBJECT = "ff_vds"
-- Guard on helix.dryer itself: builds before 1.2 don't have it.
local NATIVE = helix.dryer ~= nil and helix.dryer.native(OBJECT) == true
local NATIVE_TEXT = "HelixScreen shows the VDS itself: use its Dryer widget"
local CHAMBERS = { "a", "b" }
-- ff-vds's VDS_DRY limits when the status object has none (ff-vds 0.1.0)
local TEMP_MIN, TEMP_MAX = 45, 85
local MINUTES_MIN, MINUTES_MAX = 60, 48 * 60
-- The VDS's stored presets: config keys (temperature, minutes)
local PRESETS = { { "PLA", "E", "F" }, { "PETG", "G", "H" }, { "ABS", "I", "J" } }
local FAULT_TEXT = {
    humidity_sensor = "humidity sensor",
    thermistor = "thermistor",
    over_temperature = "over temperature",
    fan = "fan",
}

-- Subjects -------------------------------------------------------------------------

local S = {}
local function str(name, init) S[name] = helix.subject.string(name, init or "") end
local function int(name, init) S[name] = helix.subject.int(name, init or 0) end

str("status", "Looking for ff-vds...")
int("online", 0)
str("find_text", "")
int("finding", 0)
int("compact", 0)
str("tile_a", "VDS")
str("tile_b", "")
for i = 1, #PRESETS do str("p" .. i .. "_label", PRESETS[i][1]) end
for _, c in ipairs(CHAMBERS) do
    str(c .. "_state", "-")
    str(c .. "_temp", "-")
    str(c .. "_hum", "-")
    str(c .. "_left", "")
    str(c .. "_total", "")
    str(c .. "_faults", "")
    str(c .. "_auto_label", "Auto dehumidify: off")
    int(c .. "_has_left")
    int(c .. "_has_fault")
    int(c .. "_running")
    int(c .. "_drying")
end

-- State ----------------------------------------------------------------------------

local generation = 0         -- bumps on every restart, so stale async work stops
local subscription = nil
local vds = {}               -- the ff_vds status object, merged
local was_running = {}       -- per chamber, for the "finished" toast
local user_stopped = {}      -- per chamber: a stop or pause from this screen
local custom = { temp = 55, hours = 8 }
local page = nil
local find_id = nil          -- the probe id "Find the VDS" waits for
local find_result            -- defined with "Finding the VDS" below

local function trim(s)
    if type(s) ~= "string" then return "" end
    return (s:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function num(v, default)
    v = tonumber(v)
    if v == nil then return default end
    return math.floor(v + 0.5)
end

local function hm(minutes)
    minutes = math.max(0, num(minutes, 0))
    return string.format("%d:%02d", minutes // 60, minutes % 60)
end

-- "8 h", "1.5 h", "90 min"
local function duration(minutes)
    minutes = num(minutes, 0)
    if minutes % 60 == 0 then return string.format("%d h", minutes // 60) end
    if minutes % 30 == 0 then return string.format("%.1f h", minutes / 60) end
    return string.format("%d min", minutes)
end

local function limits()
    return num(vds.max_temp, TEMP_MAX), num(vds.max_minutes, MINUTES_MAX)
end

local function chamber(c)
    local ch = vds["chamber_" .. c]
    if type(ch) == "table" then return ch end
    return nil
end

local function gcode(script)
    local ok, err = helix.gcode(script)
    if not ok then
        helix.ui.toast(tostring(err or "Command failed"), "error")
        return false
    end
    return true
end

-- Showing the status -----------------------------------------------------------------

local function state_text(ch)
    if ch.paused then return "Paused" end
    if ch.drying then return "Drying" end
    if ch.dehumidifying then return "Dehumidifying" end
    return "Idle"
end

local function fault_text(ch)
    local parts = {}
    local codes = type(ch.fault_codes) == "table" and ch.fault_codes or {}
    for i, name in ipairs(type(ch.faults) == "table" and ch.faults or {}) do
        local label = FAULT_TEXT[name] or tostring(name)
        local code = codes[i]
        parts[#parts + 1] = code and (tostring(code) .. " " .. label) or label
    end
    if #parts == 0 then return "" end
    return "Fault: " .. table.concat(parts, ", ")
end

local function tile_line(c, ch)
    local name = c:upper()
    if not ch then return name .. "  -" end
    local line = string.format("%s  %d°C  %d%%", name, num(ch.temperature, 0), num(ch.humidity, 0))
    if #fault_text(ch) > 0 then return line .. "  Fault" end
    if ch.paused then
        return line .. "  Paused"
    elseif ch.drying then
        return line .. "  " .. hm(ch.remaining_minutes) .. " left"
    elseif ch.dehumidifying then
        return line .. "  Dehumidifying"
    end
    return line
end

local function show_chamber(c)
    local ch = chamber(c)
    if not ch then
        for _, k in ipairs({ "_state", "_temp", "_hum" }) do S[c .. k]:set("-") end
        S[c .. "_left"]:set("")
        S[c .. "_total"]:set("")
        S[c .. "_faults"]:set("")
        S[c .. "_has_left"]:set(0)
        S[c .. "_has_fault"]:set(0)
        S[c .. "_running"]:set(0)
        S[c .. "_drying"]:set(0)
        S["tile_" .. c]:set(tile_line(c, nil))
        return
    end
    -- Paused counts as running: Stop still applies. No time left while
    -- paused: M14 keeps counting it down while the VDS screen holds it, and
    -- nothing resumes a pause anyway.
    local running = ch.drying == true or ch.dehumidifying == true or ch.paused == true
    S[c .. "_state"]:set(state_text(ch))
    S[c .. "_temp"]:set(string.format("%d°C", num(ch.temperature, 0)))
    S[c .. "_hum"]:set(string.format("%d%%", num(ch.humidity, 0)))
    local left = num(ch.remaining_minutes, 0)
    S[c .. "_has_left"]:set((running and not ch.paused and left > 0) and 1 or 0)
    S[c .. "_left"]:set(hm(left))
    local total = num(ch.total_drying_minutes, 0)
    S[c .. "_total"]:set(total > 0 and ("Dried " .. hm(total) .. " in total") or "")
    local faults = fault_text(ch)
    S[c .. "_faults"]:set(faults)
    S[c .. "_has_fault"]:set(#faults > 0 and 1 or 0)
    S[c .. "_running"]:set(running and 1 or 0)
    S[c .. "_drying"]:set(ch.drying == true and 1 or 0)
    S[c .. "_auto_label"]:set(ch.humidity_mode and "Auto dehumidify: on" or "Auto dehumidify: off")
    S["tile_" .. c]:set(tile_line(c, ch))

    -- A chamber that stops by itself has finished (or faulted)
    if was_running[c] and not running then
        if user_stopped[c] then
            user_stopped[c] = nil
        elseif #faults > 0 then
            helix.ui.toast("VDS chamber " .. c:upper() .. " stopped: " .. faults, "error")
        else
            helix.ui.toast("VDS chamber " .. c:upper() .. " finished drying", "success")
        end
    end
    if running then user_stopped[c] = nil end
    was_running[c] = running
end

local function show_presets()
    local cfg = type(vds.config) == "table" and vds.config or {}
    for i, p in ipairs(PRESETS) do
        local t, m = tonumber(cfg[p[2]]), tonumber(cfg[p[3]])
        if t and m then
            S["p" .. i .. "_label"]:set(string.format("%s %d°C %s", p[1], num(t), duration(m)))
        else
            S["p" .. i .. "_label"]:set(p[1])
        end
    end
end

-- Finding the VDS on a USB port ------------------------------------------------------
-- ff-vds's VDS_PORTS PROBE=1 asks each free USB serial port for a VDS and puts
-- the answer in printer.ff_vds.probe; VDS_SET_PORT saves the port for
-- serial: auto, used from the next Klipper restart.

local function busy_printing()
    local s = helix.printer.get("print_state")
    return s == "printing" or s == "paused"
end

local function offer_restart()
    if busy_printing() then
        helix.ui.toast("Port saved. Restart Klipper after the print to use it", "success")
        return
    end
    helix.ui.confirm("Restart Klipper now?",
        "ff-vds uses the saved port after a Klipper restart.",
        { confirm_text = "Restart", on_confirm = function() gcode("RESTART") end })
end

local function use_port(port)
    if gcode("VDS_SET_PORT PORT=" .. port) then offer_restart() end
end

find_result = function()
    local pr = vds.probe
    if find_id == nil or type(pr) ~= "table" then return end
    if pr.state == "running" then
        S.finding:set(1)
        return
    end
    if pr.state ~= "done" or (tonumber(pr.id) or 0) < find_id then return end
    find_id = nil
    S.finding:set(0)
    local lines = type(pr.lines) == "table" and pr.lines or {}
    S.find_text:set(table.concat(lines, "\n"))
    local found = type(pr.found) == "table" and pr.found or {}
    local first = found[1]
    if type(first) ~= "table" or trim(first.port) == "" then
        helix.ui.toast("No VDS answered on the USB ports. Check the adapter wiring (swap A and B)", "warning")
        return
    end
    local port = trim(first.port)
    if port == trim(vds.port) and vds.connected then
        helix.ui.toast("The VDS is already connected on " .. port, "success")
        return
    end
    local more = #found > 1 and string.format(" (%d VDS answered; this is the first)", #found) or ""
    helix.ui.confirm("VDS found",
        string.format("A VDS answered on %s, firmware %s%s. Use this port?", port,
            trim(first.version) ~= "" and trim(first.version) or "?", more),
        { confirm_text = "Use this port", on_confirm = function() use_port(port) end })
end

local function find_vds()
    if vds.connected == nil then
        helix.ui.toast("ff-vds is not on this printer", "error")
        return
    end
    if type(vds.probe) ~= "table" then
        helix.ui.toast("Update ff-vds first: this version can't search the USB ports", "warning")
        return
    end
    if find_id ~= nil then
        helix.ui.toast("Already looking for the VDS")
        return
    end
    if gcode("VDS_PORTS PROBE=1") then
        find_id = (tonumber(vds.probe.id) or 0) + 1
        S.finding:set(1)
        S.find_text:set("Looking for the VDS on the USB ports...")
    end
end

helix.ui.on("find", find_vds)

local function refresh()
    local online = vds.connected == true and not vds.bootloader
    S.online:set(online and 1 or 0)
    local status
    if vds.connected == nil then
        status = "Looking for ff-vds..."
    elseif vds.bootloader then
        status = "The VDS is in bootloader mode and needs its firmware"
    elseif not vds.connected then
        status = "VDS not connected" .. (trim(vds.error) ~= "" and (": " .. trim(vds.error)) or "")
    else
        status = "VDS connected" .. (trim(vds.version) ~= "" and (", firmware " .. trim(vds.version)) or "")
        if vds.comm_fault then status = status .. ". The VDS reports E001 (screen communication)" end
    end
    if vds.restart_needed then
        status = status .. ". A new port is saved: restart Klipper to use it"
    end
    S.status:set(status)
    for _, c in ipairs(CHAMBERS) do show_chamber(c) end
    if NATIVE then
        S.tile_a:set("VDS: see the Dryer widget")
        S.tile_b:set("")
    elseif not online then
        S.tile_a:set(vds.connected == false and "VDS not connected" or "VDS")
        S.tile_b:set("")
    end
    show_presets()
    find_result()
end

-- Buttons ----------------------------------------------------------------------------

local function dry(c, temp, minutes)
    local max_temp, max_minutes = limits()
    temp = math.max(TEMP_MIN, math.min(max_temp, num(temp, TEMP_MIN)))
    minutes = math.max(MINUTES_MIN, math.min(max_minutes, num(minutes, MINUTES_MIN)))
    if gcode(string.format("VDS_DRY CHAMBER=%s TEMP=%d MINUTES=%d", c:upper(), temp, minutes)) then
        helix.ui.toast(string.format("Chamber %s: drying at %d°C for %s", c:upper(), temp, duration(minutes)),
            "success")
    end
end

local function preset(c, i)
    local cfg = type(vds.config) == "table" and vds.config or {}
    local p = PRESETS[i]
    local t, m = tonumber(cfg[p[2]]), tonumber(cfg[p[3]])
    if not (t and m) then
        helix.ui.toast("The VDS presets are not read yet; try again in a moment", "warning")
        return
    end
    dry(c, t, m)
end

local function custom_dry(c)
    local max_temp, max_minutes = limits()
    helix.ui.edit_number({
        title = "Chamber " .. c:upper() .. " temperature",
        value = math.min(custom.temp, max_temp), min = TEMP_MIN, max = max_temp, decimals = 0, unit = "°C",
        default = 55,
        on_accept = function(temp)
            custom.temp = num(temp, custom.temp)
            helix.ui.edit_number({
                title = "Chamber " .. c:upper() .. " drying time",
                value = math.min(custom.hours, max_minutes / 60), min = MINUTES_MIN / 60, max = max_minutes / 60,
                decimals = 1, unit = "h", default = 8,
                on_accept = function(hours)
                    custom.hours = tonumber(hours) or custom.hours
                    dry(c, custom.temp, custom.hours * 60)
                end,
            })
        end,
    })
end

local function stop(c)
    user_stopped[c] = true
    if not gcode("VDS_STOP CHAMBER=" .. c:upper()) then user_stopped[c] = nil end
end

-- The VDS has no resume: VDS_DRY starts the timer over, VDS_STOP ends it.
local function pause(c)
    if gcode("VDS_PAUSE CHAMBER=" .. c:upper()) then
        helix.ui.toast("Chamber " .. c:upper() .. " paused: heater and timer stopped. A preset or Custom starts it over",
            "info")
    end
end

local function toggle_auto(c)
    local ch = chamber(c)
    if not ch then return end
    if not ch.humidity_mode then
        gcode("VDS_AUTO_DEHUMIDIFY CHAMBER=" .. c:upper() .. " ENABLE=1")
        return
    end
    local function off()
        user_stopped[c] = true
        if not gcode("VDS_AUTO_DEHUMIDIFY CHAMBER=" .. c:upper() .. " ENABLE=0") then user_stopped[c] = nil end
    end
    if ch.drying or ch.dehumidifying or ch.paused then
        helix.ui.confirm("Turn auto dehumidify off?",
            "This also stops chamber " .. c:upper() .. ", which is running now.",
            { severity = "warning", confirm_text = "Turn off", on_confirm = off })
    else
        off()
    end
end

for _, c in ipairs(CHAMBERS) do
    for i = 1, #PRESETS do
        helix.ui.on(c .. "_p" .. i, function() preset(c, i) end)
    end
    helix.ui.on(c .. "_custom", function() custom_dry(c) end)
    helix.ui.on(c .. "_stop", function() stop(c) end)
    helix.ui.on(c .. "_pause", function() pause(c) end)
    helix.ui.on(c .. "_auto", function() toggle_auto(c) end)
end

helix.ui.on("open", function()
    if NATIVE then
        helix.ui.toast(NATIVE_TEXT)
        return
    end
    if page and page.is_open() then return end
    page = helix.ui.overlay("ff-vds__page", { on_close = function() page = nil end })
end)

-- Start and stop -------------------------------------------------------------------

local function merge(update, snapshot)
    if snapshot then vds = {} end
    local fields = type(update) == "table" and update[OBJECT] or nil
    if type(fields) ~= "table" then return end
    for k, v in pairs(fields) do vds[k] = v end
end

local function unsubscribe()
    generation = generation + 1
    if subscription then subscription:cancel() end
    subscription = nil
end

local function start()
    unsubscribe()
    local gen = generation
    -- Klipper answers an object it doesn't have with an empty table.
    local res = helix.moonraker.query({ [OBJECT] = { "connected" } })
    if gen ~= generation then return end
    if type(res) == "table" and type(res.result) == "table" then res = res.result end
    local found = type(res) == "table" and (res.status or res) or {}
    if type(found[OBJECT]) ~= "table" or found[OBJECT].connected == nil then
        vds = {}
        S.status:set("ff-vds is not on this printer: install it and add [ff_vds] to printer.cfg")
        S.tile_a:set("ff-vds not installed")
        S.tile_b:set("")
        S.online:set(0)
        helix.log.info("ff-vds is not on this printer")
        return
    end
    subscription = helix.moonraker.subscribe({
        [OBJECT] = { "connected", "bootloader", "comm_fault", "error", "version", "config",
                     "chamber_a", "chamber_b", "max_temp", "max_minutes", "port", "probe",
                     "restart_needed" },
    }, function(update, snapshot)
        if gen ~= generation then return end
        merge(update, snapshot)
        refresh()
    end)
end

helix.widget("tile", {
    on_size = function(cols, rows)
        S.compact:set((cols < 2 and rows < 2) and 1 or 0)
    end,
})

-- A printer switch reloads every plugin; a Moonraker reconnect keeps it, so look
-- again when the connection comes back.
helix.printer.watch("connected", function(c)
    if c then start() end
end)

function on_unload()
    unsubscribe()
end

if helix.printer.get("connected") == true then start() end
