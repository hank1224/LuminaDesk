// LuminaDesk v4 GNOME Shell 46-50 Multi-Monitor Native GPU Extension
// Orchestrates per-monitor MonitorGalleryHost instances, GPU GLSL Liquid Glass + Spatial RBF,
// native 16-bit P3 PQ HDR photo cards, embedded Video-in-Collage, cross-monitor card selection,
// DING-piercing desktop interaction, occlusion reporting, Top-Bar menu, and visual self-verification.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {MonitorGalleryHost} from './monitorHost.js';
import {LuminaPanelButton} from './panelMenu.js';
import {
    BackgroundFrameHolder,
    VideoShellBridge,
    getOccludedMonitorIndices,
    isActorOnDesktop,
} from './videoBridge.js';

const DECODER = new TextDecoder('utf-8');
const INSPECT_REQ_PATH = `${GLib.get_user_runtime_dir()}/luminadesk-inspect.req`;

function readJson(path) {
    try {
        const [ok, bytes] = GLib.file_get_contents(path);
        if (!ok || !bytes)
            return null;
        return JSON.parse(DECODER.decode(bytes));
    } catch (_e) {
        return null;
    }
}

function atomicWriteJson(path, obj) {
    try {
        const file = Gio.File.new_for_path(path);
        const parent = file.get_parent();
        if (parent && !parent.query_exists(null))
            parent.make_directory_with_parents(null);
        const tmp = `${path}.tmp-${Date.now()}`;
        GLib.file_set_contents(tmp, `${JSON.stringify(obj, null, 2)}\n`);
        Gio.File.new_for_path(tmp).move(file, Gio.FileCopyFlags.OVERWRITE, null, null);
        return true;
    } catch (e) {
        console.warn(`[luminadesk] atomicWriteJson(${path}) failed: ${e}`);
        return false;
    }
}

function fileMtimeMs(path) {
    try {
        const info = Gio.File.new_for_path(path).query_info(
            'time::modified,time::modified-usec',
            Gio.FileQueryInfoFlags.NONE,
            null
        );
        const sec = info.get_attribute_uint64('time::modified');
        const usec = info.get_attribute_uint32('time::modified-usec');
        return sec * 1000 + Math.floor(usec / 1000);
    } catch (_e) {
        return 0;
    }
}

function isOverviewOrLockBackground(actor) {
    const ov = Main.overview?._overview || null;
    const shield = Main.screenShield?.actor || Main.screenShield?._lockScreenGroup || null;
    for (let a = actor; a; a = a.get_parent?.()) {
        if ((ov && a === ov) || (shield && a === shield))
            return true;
        const cname = a.constructor?.name || '';
        if (cname.includes('WorkspaceBackground') || cname.includes('Overview') || cname.includes('Lock'))
            return true;
    }
    return false;
}

function sanitizeConnector(connector) {
    return String(connector || 'DP-1').replace(/[^A-Za-z0-9_-]/g, '') || 'DP-1';
}

export default class LuminaDeskExtension extends Extension {
    enable() {
        this._cacheDir = `${GLib.get_user_cache_dir()}/luminadesk`;
        this._ctrlDir = `${this._cacheDir}/ctrl`;
        this._statePath = `${this._cacheDir}/state.json`;
        this._pausedPath = `${this._cacheDir}/paused_monitors.json`;
        this._reloadReqPath = `${this._cacheDir}/reload.req`;
        this._verifyJsonPath = `${this._cacheDir}/verify_state.json`;

        this._installDir = this._resolveInstallDir();
        const {cfgDir, settingsPath, exampleSettings} = this._resolveSettingsPaths();
        this._configDir = cfgDir;
        this._settingsPath = settingsPath;
        this._settingsExamplePath = exampleSettings;

        this._settings = readJson(this._settingsPath) || readJson(this._settingsExamplePath) || {};
        this._state = readJson(this._statePath) || {};

        this._hosts = new Map();
        this._frameMonitors = new Map();
        this._hdrColorStates = new Map();
        this._bgCloneHolders = new Map();

        this._focusedConnector = null;
        this._focusedIdx = 0;
        this._pressedBtn = null;
        this._pressClearId = 0;
        this._lastHandledClickMs = 0;
        this._pointerBtn1Down = false;
        this._lastPtrX = -9999;
        this._lastPtrY = -9999;
        this._lastPtrBtn1 = false;
        this._lastStateMtime = 0;
        this._frameMtimes = new Map();
        this._lastOccludedKey = '';
        this._lastOcclusionWriteTs = 0;
        this._inspectBusy = false;
        this._videoRetryId = 0;
        this._videoRetryCount = 0;
        this._overviewShowingId = 0;
        this._overviewHiddenId = 0;
        this._sessionModeId = 0;

        this._videoBridge = new VideoShellBridge(
            bgActor => this._attachBackgroundClone(bgActor),
            (_win, winActor) => this._onVideoSurfaceReady(winActor)
        );
        this._videoBridge.enable();

        this._panelBtn = new LuminaPanelButton({
            openSettings: () => this._launchSettings(),
            nextPhoto: () => this._sendControl('next'),
            toggleMute: () => this._sendControl('toggle_mute'),
            swapMonitors: () => this._swapMonitorModes(),
            togglePause: () => this._sendControl('pause_toggle'),
        });
        Main.panel.addToStatusArea(this.uuid, this._panelBtn, 0, 'right');

        this._bgChildAddedId = Main.layoutManager._backgroundGroup.connect('child-added', (_g, child) => {
            for (const host of this._hosts.values()) {
                if (child === host.container)
                    return;
            }
            this._ensureStacking();
        });

        this._monitorsChangedId = Main.layoutManager.connect('monitors-changed', () => {
            this._reloadAll();
        });

        this._stageEventId = global.stage.connect('captured-event', (_stage, event) => this._onStageEvent(event));
        this._pointerPollId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 80, () => {
            this._pollPointer();
            return GLib.SOURCE_CONTINUE;
        });

        this._overviewShowingId = Main.overview.connect('showing', () => this._updateBackgroundCloneVisibility());
        this._overviewHiddenId = Main.overview.connect('hidden', () => this._updateBackgroundCloneVisibility());
        this._sessionModeId = Main.sessionMode.connect('updated', () => this._updateBackgroundCloneVisibility());

        this._rebuildHosts();
        this._attachExistingBackgroundClones();
        this._setupInspectHook();
        this._syncOcclusionState();

        this._timerId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 1, () => {
            try {
                if (GLib.file_test(this._reloadReqPath, GLib.FileTest.EXISTS)) {
                    try {
                        GLib.unlink(this._reloadReqPath);
                    } catch (_e) {}
                    this._reloadAll();
                }
                const stMt = fileMtimeMs(this._statePath);
                if (stMt > 0 && stMt !== this._lastStateMtime) {
                    const nextState = readJson(this._statePath);
                    if (nextState) {
                        this._state = nextState;
                        this._lastStateMtime = stMt;
                    }
                }
                for (const host of this._hosts.values()) {
                    const fpath = this._framePathFor(host.connector);
                    const fMt = fileMtimeMs(fpath);
                    if (fMt > 0 && fMt !== (this._frameMtimes.get(host.connector) || 0)) {
                        this._frameMtimes.set(host.connector, fMt);
                        const f = readJson(fpath);
                        if (f) {
                            const res = host.applyFrame(f, true);
                            if (res === true)
                                this._onHostFrameUpdated(host, f);
                            else if (res === 'meta')
                                this._onHostFrameMetaUpdated(host, f);
                        }
                    }
                    if (host.layoutMode === 'hud_and_gallery') {
                        host.setSettingsAndState(this._settings, this._state, true);
                    }
                    if (host._frame?.video?.slot && !host._frame.video.is_still &&
                        !host.videoHolder?.visible && this._videoBridge?.videoWindow) {
                        this._rebindActiveVideo();
                    }
                }
                this._syncOcclusionState();
                if (GLib.file_test(INSPECT_REQ_PATH, GLib.FileTest.EXISTS))
                    this._runInspectCapture();
            } catch (e) {
                console.error(`[luminadesk] tick error: ${e}`);
            }
            return GLib.SOURCE_CONTINUE;
        });
    }

    disable() {
        if (this._timerId) {
            GLib.Source.remove(this._timerId);
            this._timerId = 0;
        }
        if (this._pointerPollId) {
            GLib.Source.remove(this._pointerPollId);
            this._pointerPollId = 0;
        }
        if (this._pressClearId) {
            GLib.Source.remove(this._pressClearId);
            this._pressClearId = 0;
        }
        if (this._videoRetryId) {
            GLib.Source.remove(this._videoRetryId);
            this._videoRetryId = 0;
        }
        if (this._inspectMonitor) {
            if (this._inspectMonitorId)
                this._inspectMonitor.disconnect(this._inspectMonitorId);
            this._inspectMonitor.cancel();
            this._inspectMonitor = null;
            this._inspectMonitorId = 0;
        }
        if (this._stageEventId) {
            global.stage.disconnect(this._stageEventId);
            this._stageEventId = 0;
        }
        if (this._bgChildAddedId) {
            Main.layoutManager._backgroundGroup.disconnect(this._bgChildAddedId);
            this._bgChildAddedId = 0;
        }
        if (this._monitorsChangedId) {
            Main.layoutManager.disconnect(this._monitorsChangedId);
            this._monitorsChangedId = 0;
        }
        if (this._overviewShowingId) {
            Main.overview.disconnect(this._overviewShowingId);
            this._overviewShowingId = 0;
        }
        if (this._overviewHiddenId) {
            Main.overview.disconnect(this._overviewHiddenId);
            this._overviewHiddenId = 0;
        }
        if (this._sessionModeId) {
            Main.sessionMode.disconnect(this._sessionModeId);
            this._sessionModeId = 0;
        }
        this._clearFrameMonitors();
        this._destroyHosts();
        this._destroyBackgroundClones();
        if (this._videoBridge) {
            this._videoBridge.disable();
            this._videoBridge = null;
        }
        if (this._panelBtn) {
            this._panelBtn.destroy();
            this._panelBtn = null;
        }
        this._hdrColorStates?.clear();
    }

    _resolveInstallDir() {
        const dataInstall = `${GLib.get_user_data_dir()}/luminadesk`;
        if (GLib.file_test(`${dataInstall}/platforms/linux/core/settings_ui_linux.py`, GLib.FileTest.IS_REGULAR))
            return dataInstall;
        // Legacy fallback only for pre-standalone installs that still carry a repo_root marker
        const legacyMarker = `${GLib.get_user_config_dir()}/luminadesk/repo_root`;
        try {
            const [ok, bytes] = GLib.file_get_contents(legacyMarker);
            if (ok && bytes) {
                const p = DECODER.decode(bytes).trim();
                if (p && GLib.file_test(`${p}/platforms/linux/core/settings_ui_linux.py`, GLib.FileTest.IS_REGULAR))
                    return p;
            }
        } catch (_e) {}
        return dataInstall;
    }

    _resolveSettingsPaths() {
        const cfgDir = `${GLib.get_user_config_dir()}/luminadesk`;
        const xdgSettings = `${cfgDir}/settings.json`;
        const installSettings = `${this._installDir}/config/settings.json`;
        const exampleSettings = `${this._installDir}/config/settings.example.json`;
        const settingsPath = (
            GLib.file_test(xdgSettings, GLib.FileTest.IS_REGULAR) ||
            !GLib.file_test(installSettings, GLib.FileTest.IS_REGULAR)
        ) ? xdgSettings : installSettings;
        return {cfgDir, settingsPath, exampleSettings};
    }

    _framePathFor(connector) {
        return `${this._cacheDir}/frame_${sanitizeConnector(connector)}.json`;
    }

    _sendControl(cmd) {
        try {
            const dir = Gio.File.new_for_path(this._ctrlDir);
            if (!dir.query_exists(null))
                dir.make_directory_with_parents(null);
            const fname = `${this._ctrlDir}/cmd_${Date.now()}_${Math.floor(Math.random() * 900 + 100)}.txt`;
            const tmp = `${fname}.tmp`;
            GLib.file_set_contents(tmp, `${cmd.trim()}\n`);
            Gio.File.new_for_path(tmp).move(Gio.File.new_for_path(fname), Gio.FileCopyFlags.OVERWRITE, null, null);
            return true;
        } catch (e) {
            console.warn(`[luminadesk] sendControl("${cmd}") failed: ${e}`);
            return false;
        }
    }

    _launchSettings() {
        try {
            const script = `${this._installDir}/platforms/linux/core/settings_ui_linux.py`;
            const argv = [
                'python3',
                script,
                '--root',
                this._installDir,
                '--config-dir',
                this._configDir,
            ];
            GLib.spawn_async(null, argv, null, GLib.SpawnFlags.SEARCH_PATH, null);
        } catch (e) {
            console.error(`[luminadesk] Failed to launch Settings UI: ${e}`);
        }
    }

    _swapMonitorModes() {
        const list = this._enumerateMonitors();
        if (list.length < 2)
            return;
        const cfg = readJson(this._settingsPath) || readJson(this._settingsExamplePath) || {};
        const modes = this._resolveModes(cfg, list);
        const c0 = list[0].connector;
        const c1 = list[1].connector;
        cfg.monitors = cfg.monitors || {};
        cfg.monitors[c0] = {mode: modes[c1] || 'off'};
        cfg.monitors[c1] = {mode: modes[c0] || 'off'};
        atomicWriteJson(this._settingsPath, cfg);
        this._sendControl('reload');
        this._reloadAll();
    }

    _collectCandidateConnectors() {
        const set = new Set([
            'DP-1', 'DP-2', 'DP-3', 'DP-4', 'DP-5', 'DP-6', 'DP-7', 'DP-8',
            'HDMI-1', 'HDMI-2', 'HDMI-3', 'HDMI-4',
            'HDMI-A-1', 'HDMI-A-2', 'HDMI-A-3', 'HDMI-A-4',
            'eDP-1', 'eDP-2', 'DVI-D-1', 'DVI-D-2', 'DVI-I-1', 'USB-C-1', 'USB-C-2',
            'Meta-0', 'Meta-1', 'Meta-2', 'Meta-3', 'Virtual-1', 'Virtual-2',
        ]);
        try {
            const drmDir = Gio.File.new_for_path('/sys/class/drm');
            const en = drmDir.enumerate_children('standard::name', Gio.FileQueryInfoFlags.NONE, null);
            let info;
            while ((info = en.next_file(null)) !== null) {
                const name = info.get_name();
                const m = /^card\d+-(.+)$/.exec(name);
                if (m && m[1])
                    set.add(m[1]);
            }
            en.close(null);
        } catch (_e) {}
        return [...set];
    }

    _enumerateMonitors() {
        const mons = Main.layoutManager.monitors || [];
        const manager = global.backend?.get_monitor_manager?.();
        const candidates = this._collectCandidateConnectors();
        const out = [];
        for (const m of mons) {
            let conn = null;
            if (typeof manager?.get_connector_for_monitor === 'function')
                conn = manager.get_connector_for_monitor(m.index);
            if (!conn && typeof manager?.get_monitor_for_connector === 'function') {
                for (const cand of candidates) {
                    if (manager.get_monitor_for_connector(cand) === m.index) {
                        conn = cand;
                        break;
                    }
                }
            }
            out.push({
                monitor: m,
                connector: conn || `MONITOR-${m.index}`,
                primary: m.index === Main.layoutManager.primaryIndex,
            });
        }
        return out;
    }

    _resolveModes(settings, monList) {
        const cfgMons = settings?.monitors || {};
        const valid = new Set(['hud_and_gallery', 'gallery_only', 'off']);
        const hasExact = monList.some(m => cfgMons[m.connector] && valid.has(cfgMons[m.connector].mode));
        const modes = {};
        let secIdx = 0;
        for (const m of monList) {
            const exact = cfgMons[m.connector];
            if (exact && valid.has(exact.mode)) {
                modes[m.connector] = exact.mode;
                continue;
            }
            if (!hasExact) {
                const alias = m.primary ? 'DISPLAY1' : `DISPLAY${secIdx + 2}`;
                if (!m.primary)
                    secIdx++;
                if (cfgMons[alias] && valid.has(cfgMons[alias].mode)) {
                    modes[m.connector] = cfgMons[alias].mode;
                    continue;
                }
            }
            modes[m.connector] = m.primary ? 'hud_and_gallery' : 'off';
        }
        return modes;
    }

    _clearFrameMonitors() {
        for (const {mon, id} of this._frameMonitors.values()) {
            try {
                if (id)
                    mon.disconnect(id);
                mon.cancel();
            } catch (_e) {}
        }
        this._frameMonitors.clear();
    }

    _destroyHosts() {
        for (const host of this._hosts.values())
            host.destroy();
        this._hosts.clear();
    }

    _reloadAll() {
        this._settings = readJson(this._settingsPath) || readJson(this._settingsExamplePath) || this._settings;
        this._rebuildHosts();
        this._refreshBackgroundClones();
    }

    _rebuildHosts() {
        this._clearFrameMonitors();
        this._destroyHosts();

        const monList = this._enumerateMonitors();
        const modes = this._resolveModes(this._settings, monList);
        const callbacks = {
            getFocusedPhotoInfo: hudHost => this._getFocusedPhotoInfo(hudHost),
            getAudibleState: () => this._getAudibleState(),
            getTotalActiveMonitors: () => this._hosts.size,
        };

        const summaryParts = [];
        for (const m of monList) {
            const mode = modes[m.connector] || 'off';
            if (mode === 'off')
                continue;
            const host = new MonitorGalleryHost(m.monitor, m.connector, mode, this._hdrColorStates, callbacks);
            host.setSettingsAndState(this._settings, this._state);
            Main.layoutManager._backgroundGroup.add_child(host.container);
            this._hosts.set(m.connector, host);
            summaryParts.push(`${m.connector}: ${mode === 'hud_and_gallery' ? 'HUD' : 'Wall'}`);

            const fpath = this._framePathFor(m.connector);
            const initFrame = readJson(fpath);
            this._frameMtimes.set(m.connector, fileMtimeMs(fpath));
            if (initFrame)
                host.applyFrame(initFrame, false);

            try {
                const file = Gio.File.new_for_path(fpath);
                const fmon = file.monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, null);
                const fid = fmon.connect('changed', (_fm, _f, _o, ev) => {
                    if (ev === Gio.FileMonitorEvent.CHANGES_DONE_HINT ||
                        ev === Gio.FileMonitorEvent.MOVED_IN ||
                        ev === Gio.FileMonitorEvent.RENAMED ||
                        ev === Gio.FileMonitorEvent.CHANGED ||
                        ev === Gio.FileMonitorEvent.CREATED) {
                        this._frameMtimes.set(m.connector, fileMtimeMs(fpath));
                        const nf = readJson(fpath);
                        if (nf) {
                            const res = host.applyFrame(nf, true);
                            if (res === true)
                                this._onHostFrameUpdated(host, nf);
                            else if (res === 'meta')
                                this._onHostFrameMetaUpdated(host, nf);
                        }
                    }
                });
                this._frameMonitors.set(m.connector, {mon: fmon, id: fid});
            } catch (e) {
                console.warn(`[luminadesk] frame monitor setup failed for ${m.connector}: ${e}`);
            }
        }

        const hudHost = [...this._hosts.values()].find(h => h.layoutMode === 'hud_and_gallery') || [...this._hosts.values()][0];
        this._focusedConnector = hudHost ? hudHost.connector : null;
        this._focusedIdx = 0;
        this._syncFocusToAllHosts();
        this._ensureStacking();
        this._refreshBackgroundClones();
        this._panelBtn?.setStatusSummary(summaryParts.length > 0 ? `LuminaDesk · ${summaryParts.join(' | ')}` : 'LuminaDesk · Idle');
        this._rebindActiveVideo();
    }

    _onHostFrameUpdated(host, frame) {
        if (host.connector === this._focusedConnector) {
            this._focusedIdx = 0;
            this._syncFocusToAllHosts();
        }
        this._repaintAllHuds();
        this._refreshBackgroundClones();
        if (frame.video)
            this._rebindActiveVideo();
    }

    _onHostFrameMetaUpdated(host, frame) {
        // In-place updates (e.g., deferred boot HDR video launch setting native_hdr_video=true,
        // mute toggle, or async geocode resolution) must immediately refresh cross-monitor HUDs.
        this._repaintAllHuds();
        if (frame.video && !frame.video.is_still && !host.videoHolder?.visible)
            this._rebindActiveVideo();
    }

    _ensureStacking() {
        const group = Main.layoutManager._backgroundGroup;
        for (const host of this._hosts.values()) {
            if (host.container && host.container.get_parent() === group)
                group.set_child_above_sibling(host.container, null);
        }
    }

    _getFocusedPhotoInfo(fallbackHudHost) {
        let host = this._focusedConnector ? this._hosts.get(this._focusedConnector) : null;
        if (!host || !host._frame)
            host = fallbackHudHost;
        return {
            frame: host?._frame || null,
            selectedIdx: host?.connector === this._focusedConnector ? this._focusedIdx : 0,
            photoDisplayHdr: Boolean(host?._frame?.monitor_hdr_active),
        };
    }

    _getAudibleState() {
        for (const host of this._hosts.values()) {
            const v = host._frame?.video;
            if (v && !v.is_still && !v.boomerang && v.has_audio)
                return {hasAudible: true, muted: Boolean(v.muted), monitor: host.connector};
        }
        return {hasAudible: false, muted: true, monitor: null};
    }

    _syncFocusToAllHosts() {
        for (const host of this._hosts.values()) {
            const isFoc = host.connector === this._focusedConnector;
            host.setFocusState(isFoc, isFoc ? this._focusedIdx : 0);
        }
        this._repaintAllHuds();
    }

    _repaintAllHuds() {
        for (const host of this._hosts.values()) {
            if (host.layoutMode === 'hud_and_gallery')
                host.repaintHud();
        }
    }

    _rebindActiveVideo() {
        if (!this._videoBridge?.videoWindow)
            return;
        for (const host of this._hosts.values()) {
            const v = host._frame?.video;
            if (v && v.slot) {
                this._videoBridge.repositionAndBind(host.monitor, v.slot);
                return;
            }
        }
    }

    _clearVideoRetry() {
        if (this._videoRetryId) {
            GLib.Source.remove(this._videoRetryId);
            this._videoRetryId = 0;
        }
        this._videoRetryCount = 0;
    }

    _onVideoSurfaceReady(winActor) {
        if (!winActor) {
            this._clearVideoRetry();
            for (const host of this._hosts.values()) {
                host.videoHolder.setSource(null);
                host.videoHolder.visible = false;
                host.videoHolder.opacity = 0;
            }
            return;
        }
        let needRetry = false;
        for (const host of this._hosts.values()) {
            const v = host._frame?.video;
            if (v && v.slot && !v.is_still) {
                // Position hidden mpv window without re-entering _onVideoSurfaceReady (prevents recursion)
                this._videoBridge.repositionWindow(host.monitor, v.slot);
                const ok = host.bindVideoActor(winActor);
                if (!ok)
                    needRetry = true;
            } else {
                host.videoHolder.setSource(null);
                host.videoHolder.visible = false;
                host.videoHolder.opacity = 0;
            }
        }
        if (needRetry && this._videoRetryCount < 10) {
            this._videoRetryCount++;
            if (this._videoRetryId)
                GLib.Source.remove(this._videoRetryId);
            this._videoRetryId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 250, () => {
                this._videoRetryId = 0;
                const win = this._videoBridge?.videoWindow;
                const act = win?.get_compositor_private?.();
                if (act)
                    this._onVideoSurfaceReady(act);
                return GLib.SOURCE_REMOVE;
            });
        } else if (!needRetry) {
            this._clearVideoRetry();
        }
    }

    _backgroundCloneSourceFor(monitorIndex, staticOnly = false) {
        for (const host of this._hosts.values()) {
            if (host.monitor.index === monitorIndex && host.container?.visible)
                return staticOnly ? (host._bgBack || host.container) : host.container;
        }
        return null;
    }

    _attachBackgroundClone(backgroundActor) {
        if (!backgroundActor || !this._bgCloneHolders)
            return;
        if (backgroundActor.get_parent() === Main.layoutManager._backgroundGroup)
            return;
        if (backgroundActor.get_children().some(child => child instanceof BackgroundFrameHolder))
            return;

        const isOverview = isOverviewOrLockBackground(backgroundActor);
        const holder = new BackgroundFrameHolder(backgroundActor.monitor);
        const replacedLayout = !(backgroundActor.layout_manager instanceof Clutter.BinLayout);
        const originalLayout = replacedLayout ? backgroundActor.layout_manager : null;
        this._bgCloneHolders.set(holder, {replacedLayout, originalLayout, isOverview});
        holder.connect('destroy', () => this._bgCloneHolders?.delete(holder));

        if (replacedLayout)
            backgroundActor.layout_manager = new Clutter.BinLayout();
        backgroundActor.add_child(holder);
        // For persistent panel/blur-my-shell backgrounds, clone ONLY the static adaptive gradient
        // (_bgBack) instead of live 60fps video containers to prevent 60fps Dual-Kawase blur thrashing.
        const src = this._backgroundCloneSourceFor(holder.monitorIndex, !isOverview);
        holder.setSource(src);
        if (isOverview)
            holder.visible = Boolean(src) && Boolean(Main.overview.visible || Main.sessionMode.isLocked);
        backgroundActor.queue_redraw();
    }

    _updateBackgroundCloneVisibility() {
        if (!this._bgCloneHolders)
            return;
        const showOverview = Boolean(Main.overview.visible || Main.sessionMode.isLocked);
        for (const [holder, meta] of this._bgCloneHolders.entries()) {
            if (meta.isOverview) {
                const hasSrc = Boolean(this._backgroundCloneSourceFor(holder.monitorIndex, false));
                holder.visible = hasSrc && showOverview;
            }
        }
    }

    _attachExistingBackgroundClones() {
        const visit = actor => {
            if (actor instanceof Meta.BackgroundActor) {
                this._attachBackgroundClone(actor);
                return;
            }
            for (const child of actor.get_children())
                visit(child);
        };
        visit(global.stage);
    }

    _refreshBackgroundClones() {
        if (!this._bgCloneHolders)
            return;
        const showOverview = Boolean(Main.overview.visible || Main.sessionMode.isLocked);
        for (const [holder, meta] of this._bgCloneHolders.entries()) {
            const src = this._backgroundCloneSourceFor(holder.monitorIndex, !meta.isOverview);
            holder.setSource(src);
            if (meta.isOverview)
                holder.visible = Boolean(src) && showOverview;
            holder.get_parent()?.queue_redraw();
        }
    }

    _destroyBackgroundClones() {
        if (!this._bgCloneHolders)
            return;
        for (const [holder, meta] of [...this._bgCloneHolders]) {
            const parent = holder.get_parent();
            holder.setSource(null);
            holder.destroy();
            if (parent && meta.replacedLayout && parent.get_n_children() === 0)
                parent.layout_manager = meta.originalLayout;
            parent?.queue_redraw();
        }
        this._bgCloneHolders.clear();
        this._bgCloneHolders = null;
    }

    _syncOcclusionState() {
        const occIndices = getOccludedMonitorIndices();
        const paused = [];
        for (const host of this._hosts.values()) {
            if (occIndices.has(host.monitor.index))
                paused.push(host.connector);
        }
        paused.sort();
        const key = `${Main.sessionMode.isLocked ? 'L' : 'U'}:${paused.join(',')}`;
        const now = Date.now() / 1000;
        if (key !== this._lastOccludedKey || (now - this._lastOcclusionWriteTs) >= 5.0) {
            this._lastOccludedKey = key;
            this._lastOcclusionWriteTs = now;
            atomicWriteJson(this._pausedPath, {
                updated_at: now,
                locked: Boolean(Main.sessionMode.isLocked),
                paused,
            });
        }
    }

    _findHostAt(stageX, stageY) {
        for (const host of this._hosts.values()) {
            const m = host.monitor;
            if (stageX >= m.x && stageX < m.x + m.width && stageY >= m.y && stageY < m.y + m.height - 48)
                return host;
        }
        return null;
    }

    _isPointOnExposedDesktop(stageX, stageY, event = null) {
        if (Main.overview.visible || Main.sessionMode.isLocked)
            return false;
        const actor = (event ? global.stage.get_event_actor?.(event) : null)
            || global.stage.get_actor_at_pos(Clutter.PickMode.REACTIVE, stageX, stageY);
        return isActorOnDesktop(actor);
    }

    _triggerButtonFlash(host, btnName) {
        this._pressedBtn = btnName;
        host.setHudInteraction(btnName, btnName);
        if (this._pressClearId)
            GLib.Source.remove(this._pressClearId);
        this._pressClearId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 180, () => {
            this._pressClearId = 0;
            this._pressedBtn = null;
            host.setHudInteraction(host._hoveredBtn, null);
            return GLib.SOURCE_REMOVE;
        });
    }

    _handleDesktopClick(stageX, stageY, host) {
        const nowMs = Date.now();
        if (nowMs - this._lastHandledClickMs < 180)
            return false;

        const lx = stageX - host.monitor.x;
        const ly = stageY - host.monitor.y;

        const btn = host.hitTestHudButton(lx, ly);
        if (btn === 'next') {
            this._lastHandledClickMs = nowMs;
            this._triggerButtonFlash(host, 'next');
            this._sendControl('next');
            return true;
        }
        if (btn === 'audio') {
            this._lastHandledClickMs = nowMs;
            const aud = this._getAudibleState();
            if (aud.hasAudible) {
                this._triggerButtonFlash(host, 'audio');
                this._sendControl('toggle_mute');
            }
            return true;
        }

        const cardIdx = host.hitTestPhotoCard(lx, ly);
        if (cardIdx >= 0) {
            this._lastHandledClickMs = nowMs;
            this._focusedConnector = host.connector;
            this._focusedIdx = cardIdx;
            this._syncFocusToAllHosts();
            return true;
        }
        return false;
    }

    _pollPointer() {
        if (Main.overview.visible || Main.sessionMode.isLocked) {
            this._pointerBtn1Down = false;
            return;
        }
        const [stageX, stageY, mods] = global.get_pointer();
        const btn1 = Boolean(mods & Clutter.ModifierType.BUTTON1_MASK);
        if (stageX === this._lastPtrX && stageY === this._lastPtrY && btn1 === this._lastPtrBtn1)
            return;
        this._lastPtrX = stageX;
        this._lastPtrY = stageY;
        this._lastPtrBtn1 = btn1;

        const justPressed = btn1 && !this._pointerBtn1Down;
        this._pointerBtn1Down = btn1;

        const host = this._findHostAt(stageX, stageY);
        const exposed = host && this._isPointOnExposedDesktop(stageX, stageY);

        for (const h of this._hosts.values()) {
            if (exposed && h === host) {
                const lx = stageX - h.monitor.x;
                const ly = stageY - h.monitor.y;
                h.updateCursor(lx, ly);
                const hov = h.hitTestHudButton(lx, ly);
                h.setHudInteraction(hov, this._pressedBtn);
            } else {
                h.updateCursor(-9999, -9999);
                h.setHudInteraction(null, null);
            }
        }

        if (exposed && justPressed)
            this._handleDesktopClick(stageX, stageY, host);
    }

    _onStageEvent(event) {
        const type = event.type();
        if (type !== Clutter.EventType.BUTTON_PRESS)
            return Clutter.EVENT_PROPAGATE;
        if (event.get_button() !== 1)
            return Clutter.EVENT_PROPAGATE;
        const [stageX, stageY] = event.get_coords();
        const host = this._findHostAt(stageX, stageY);
        if (!host || !this._isPointOnExposedDesktop(stageX, stageY, event))
            return Clutter.EVENT_PROPAGATE;
        return this._handleDesktopClick(stageX, stageY, host)
            ? Clutter.EVENT_STOP
            : Clutter.EVENT_PROPAGATE;
    }

    _setupInspectHook() {
        try {
            const reqFile = Gio.File.new_for_path(INSPECT_REQ_PATH);
            this._inspectMonitor = reqFile.monitor_file(Gio.FileMonitorFlags.NONE, null);
            this._inspectMonitorId = this._inspectMonitor.connect('changed', (_m, _f, _o, ev) => {
                if (ev === Gio.FileMonitorEvent.CREATED || ev === Gio.FileMonitorEvent.CHANGED ||
                    ev === Gio.FileMonitorEvent.CHANGES_DONE_HINT) {
                    this._runInspectCapture();
                }
            });
        } catch (e) {
            console.warn(`[luminadesk] inspect hook failed: ${e}`);
        }
    }

    _runInspectCapture() {
        if (this._inspectBusy)
            return;
        this._inspectBusy = true;
        try {
            GLib.unlink(INSPECT_REQ_PATH);
        } catch (_e) {}

        const hosts = [...this._hosts.values()];
        const results = {};
        const finish = () => {
            atomicWriteJson(this._verifyJsonPath, {
                supported: true,
                captured_at: Date.now() / 1000,
                focused_connector: this._focusedConnector,
                focused_idx: this._focusedIdx,
                video_minimized: this._videoBridge?.videoWindow ? Boolean(this._videoBridge.videoWindow.minimized) : null,
                monitors: results,
            });
            this._inspectBusy = false;
        };

        if (hosts.length === 0) {
            finish();
            return;
        }

        const captureNext = idx => {
            if (idx >= hosts.length) {
                finish();
                return;
            }
            const host = hosts[idx];
            const m = host.monitor;
            const pngPath = `${this._cacheDir}/verify_${sanitizeConnector(host.connector)}.png`;
            const info = host.inspectInfo();
            info.screenshot_path = pngPath;
            info.screenshot_ok = false;
            results[host.connector] = info;

            try {
                const outFile = Gio.File.new_for_path(pngPath);
                const stream = outFile.replace(null, false, Gio.FileCreateFlags.REPLACE_DESTINATION, null);
                const shooter = new Shell.Screenshot();
                shooter.screenshot_area(m.x, m.y, m.width, m.height, stream, (src, res) => {
                    try {
                        src.screenshot_area_finish(res);
                        info.screenshot_ok = true;
                    } catch (e) {
                        info.screenshot_error = String(e);
                    } finally {
                        try {
                            stream.close(null);
                        } catch (_e2) {}
                        captureNext(idx + 1);
                    }
                });
            } catch (e) {
                info.screenshot_error = String(e);
                captureNext(idx + 1);
            }
        };
        captureNext(0);
    }
}
