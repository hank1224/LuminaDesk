// LuminaDesk Hidden Video Bridge & Per-Monitor Occlusion Tracker
// Keeps hidden mpv (luminadesk-video) out of Overview/Alt-Tab/Dock and clones its surface into
// the target monitor's VideoHolder slot. Also reports per-monitor fullscreen/maximized/lock state.

import Clutter from 'gi://Clutter';
import GObject from 'gi://GObject';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {InjectionManager} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Background from 'resource:///org/gnome/shell/ui/background.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as WindowManager from 'resource:///org/gnome/shell/ui/windowManager.js';
import * as Workspace from 'resource:///org/gnome/shell/ui/workspace.js';
import * as WorkspaceThumbnail from 'resource:///org/gnome/shell/ui/workspaceThumbnail.js';

export const VIDEO_APP_ID = 'luminadesk-video';

export function isLuminaVideo(win) {
    if (!win)
        return false;
    if (win instanceof Meta.WindowActor)
        win = win.meta_window;
    if (!win)
        return false;
    const wm = win.get_wm_class?.() || '';
    const title = win.get_title?.() || '';
    return wm === VIDEO_APP_ID || title === VIDEO_APP_ID;
}

export function isOtherWallpaper(win) {
    if (!win)
        return false;
    const wm = win.get_wm_class?.() || '';
    const title = win.get_title?.() || '';
    return wm === 'wwe-video' || title === 'wwe-video' || wm === 'linux-wallpaperengine';
}

export function isDesktopWindow(win) {
    if (!win)
        return false;
    const wt = win.get_window_type();
    if (wt === Meta.WindowType.DESKTOP || wt === Meta.WindowType.DOCK)
        return true;
    const wm = (win.get_wm_class?.() || '').toLowerCase();
    const title = win.get_title?.() || '';
    if (title.startsWith('@!') || title.startsWith('Desktop Icons'))
        return true;
    if (wm.includes('ding') || wm === 'desktop-icons')
        return true;
    return false;
}

export function isActorOnDesktop(actor) {
    for (let a = actor; a; a = a.get_parent()) {
        if (a instanceof Meta.WindowActor) {
            const w = a.meta_window;
            return isDesktopWindow(w) || isLuminaVideo(w) || isOtherWallpaper(w);
        }
        if (a instanceof Meta.BackgroundGroup)
            return true;
    }
    return actor === global.stage;
}

export function makeUnreactive(actor) {
    if (!actor)
        return;
    actor.reactive = false;
    actor.get_children?.().forEach(makeUnreactive);
}

export function contentActor(windowActor) {
    if (!windowActor)
        return null;
    const surfaceType = GObject.type_from_name('MetaSurfaceActor');
    if (!surfaceType)
        return windowActor;
    let best = null;
    const visit = actor => {
        const isLarger = actor.width * actor.height > (best ? best.width * best.height : 0);
        if (actor.visible && GObject.type_is_a(actor.constructor.$gtype, surfaceType) && isLarger)
            best = actor;
        actor.get_children().forEach(visit);
    };
    visit(windowActor);
    return best ?? windowActor;
}

export function hasContent(windowActor) {
    if (!windowActor)
        return false;
    const texture = windowActor.get_texture?.();
    if (!texture)
        return false;
    const [ok, width, height] = texture.get_preferred_size();
    return ok && width > 0 && height > 0;
}

export const VideoClone = GObject.registerClass(
class LuminaVideoClone extends Clutter.Clone {
    vfunc_get_paint_volume(volume) {
        return volume.set_from_allocation(this);
    }
});

export const VideoHolder = GObject.registerClass(
class LuminaVideoHolder extends Clutter.Actor {
    _init() {
        super._init({
            reactive: false,
            clip_to_allocation: true,
            visible: false,
            opacity: 0,
            width: 1,
            height: 1,
        });
        this._clone = new VideoClone({reactive: false});
        this.add_child(this._clone);
        this._source = null;
        this._sourceSignals = [];
        this.connect('destroy', () => this._untrackSource());
    }

    setSource(source) {
        const changed = this._clone.source !== source;
        if (changed) {
            this._untrackSource();
            this._clone.source = source;
            if (source)
                this._trackSource(source);
        }
        if (this.visible && this.mapped)
            this.queue_relayout();
        return changed;
    }

    _trackSource(source) {
        this._source = source;
        this._sourceSignals = [
            source.connect('notify::width', () => {
                if (this.visible && this.mapped)
                    this.queue_relayout();
            }),
            source.connect('notify::height', () => {
                if (this.visible && this.mapped)
                    this.queue_relayout();
            }),
            source.connect('destroy', () => {
                this._source = null;
                this._sourceSignals = [];
            }),
        ];
    }

    _untrackSource() {
        for (const id of this._sourceSignals) {
            try {
                this._source?.disconnect(id);
            } catch (_e) {}
        }
        this._sourceSignals = [];
        this._source = null;
    }

    vfunc_get_preferred_width(_forHeight) {
        return [1, 1];
    }

    vfunc_get_preferred_height(_forWidth) {
        return [1, 1];
    }

    vfunc_allocate(box) {
        this.set_allocation(box);
        const w = box.get_width();
        const h = box.get_height();
        // Slight 2px overscan eliminates 1-2px mpv odd-width/HiDPI letterbox slivers at card edges
        this._clone.allocate(new Clutter.ActorBox({x1: -2, y1: -2, x2: w + 2, y2: h + 2}));
    }
});

export const BackgroundFrameHolder = GObject.registerClass(
class LuminaBackgroundFrameHolder extends Clutter.Actor {
    _init(monitorIndex) {
        super._init({
            x_expand: true,
            y_expand: true,
            reactive: false,
            clip_to_allocation: true,
            visible: false,
        });
        this.monitorIndex = monitorIndex;
        this._clone = new VideoClone({reactive: false});
        this.add_child(this._clone);
        this._source = null;
        this._sourceSignals = [];
        this.connect('destroy', () => this._untrackSource());
    }

    setSource(source) {
        if (this._clone.source !== source) {
            this._untrackSource();
            this._clone.source = source;
            if (source)
                this._trackSource(source);
        }
        this.visible = source !== null;
        this.queue_relayout();
        this.queue_redraw();
    }

    _trackSource(source) {
        this._source = source;
        this._sourceSignals = [
            source.connect('notify::width', () => this.queue_relayout()),
            source.connect('notify::height', () => this.queue_relayout()),
            source.connect('destroy', () => {
                this._source = null;
                this._sourceSignals = [];
            }),
        ];
    }

    _untrackSource() {
        for (const id of this._sourceSignals) {
            try {
                this._source?.disconnect(id);
            } catch (_e) {}
        }
        this._sourceSignals = [];
        this._source = null;
    }

    vfunc_get_preferred_width(_forHeight) {
        return [0, 0];
    }

    vfunc_get_preferred_height(_forWidth) {
        return [0, 0];
    }

    vfunc_allocate(box) {
        this.set_allocation(box);
        const [width, height] = [box.get_width(), box.get_height()];
        const source = this._clone.source;
        let [w, h] = [width, height];
        if (source && source.width > 0 && source.height > 0) {
            const scale = Math.max(width / source.width, height / source.height);
            [w, h] = [Math.ceil(source.width * scale), Math.ceil(source.height * scale)];
        }
        const x = Math.floor((width - w) / 2);
        const y = Math.floor((height - h) / 2);
        this._clone.allocate(new Clutter.ActorBox({x1: x, y1: y, x2: x + w, y2: y + h}));
    }
});

export function isWindowMaximized(w) {
    if (typeof w.is_maximized === 'function')
        return Boolean(w.is_maximized());
    if (typeof w.get_maximized === 'function')
        return w.get_maximized() === Meta.MaximizeFlags.BOTH;
    return Boolean(w.maximized_horizontally && w.maximized_vertically);
}

export function getOccludedMonitorIndices() {
    const out = new Set();
    if (Main.sessionMode.isLocked) {
        for (const m of (Main.layoutManager.monitors || []))
            out.add(m.index);
        return out;
    }
    const ws = global.workspace_manager.get_active_workspace();
    for (const w of global.display.list_all_windows()) {
        if (isLuminaVideo(w) || isOtherWallpaper(w) || isDesktopWindow(w))
            continue;
        if (w.minimized || !w.located_on_workspace(ws))
            continue;
        if (w.is_fullscreen() || isWindowMaximized(w))
            out.add(w.get_monitor());
    }
    return out;
}

export class VideoShellBridge {
    constructor(onAttachBackgroundClone, onVideoSurfaceReady) {
        this._onAttachBackgroundClone = onAttachBackgroundClone;
        this._onVideoSurfaceReady = onVideoSurfaceReady;
        this._injections = new InjectionManager();
        this._videoWin = null;
        this._videoWinSignals = [];
        this._actorSignals = [];
        this._reenteringHide = false;
        this._videoWaitId = 0;
        this._windowCreatedId = 0;
    }

    enable() {
        const inject = (proto, method, fn) => this._injections.overrideMethod(proto, method, fn);
        const self = this;

        inject(Background.BackgroundManager.prototype, '_createBackgroundActor', orig => function () {
            const backgroundActor = orig.call(this);
            if (this._container !== Main.layoutManager._backgroundGroup)
                self._onAttachBackgroundClone(backgroundActor);
            return backgroundActor;
        });

        for (const proto of [Workspace.Workspace.prototype, WorkspaceThumbnail.WorkspaceThumbnail.prototype]) {
            inject(proto, '_isOverviewWindow', orig => function (win) {
                return !isLuminaVideo(win) && orig.call(this, win);
            });
        }
        inject(Shell.Global.prototype, 'get_window_actors', orig => function () {
            return orig.call(this).filter(a => !isLuminaVideo(a.meta_window));
        });
        inject(Meta.Display.prototype, 'get_tab_list', orig => function (type, ws) {
            return orig.call(this, type, ws).filter(w => !isLuminaVideo(w));
        });
        inject(Meta.Window.prototype, 'is_skip_taskbar', orig => function () {
            return isLuminaVideo(this) || orig.call(this);
        });
        inject(WindowManager.WindowManager.prototype, '_shouldAnimateActor', orig => function (actor, types) {
            return !isLuminaVideo(actor.meta_window) && orig.call(this, actor, types);
        });
        inject(Shell.WindowTracker.prototype, 'get_window_app', orig => function (win) {
            return isLuminaVideo(win) ? null : orig.call(this, win);
        });
        inject(Shell.App.prototype, 'get_windows', orig => function () {
            return orig.call(this).filter(w => !isLuminaVideo(w));
        });
        inject(Shell.App.prototype, 'get_n_windows', () => function () {
            return this.get_windows().length;
        });
        inject(Shell.AppSystem.prototype, 'get_running', orig => function () {
            return orig.call(this).filter(app => app.get_n_windows() > 0);
        });

        this._windowCreatedId = global.display.connect('window-created', (_d, win) => this._maybeTrack(win));
        global.display.list_all_windows().forEach(win => this._maybeTrack(win));
    }

    disable() {
        this._untrack();
        if (this._windowCreatedId) {
            global.display.disconnect(this._windowCreatedId);
            this._windowCreatedId = 0;
        }
        if (this._injections) {
            this._injections.clear();
            this._injections = null;
        }
    }

    get videoWindow() {
        return this._videoWin;
    }

    _stopWait() {
        if (this._videoWaitId) {
            GLib.Source.remove(this._videoWaitId);
            this._videoWaitId = 0;
        }
    }

    _clearActorSignals() {
        for (const [actor, id, destroyId] of this._actorSignals) {
            try {
                if (destroyId)
                    actor.disconnect(destroyId);
                if (id)
                    actor.disconnect(id);
            } catch (_e) {}
        }
        this._actorSignals = [];
    }

    _makeInputTransparent(actor) {
        if (!actor)
            return;
        makeUnreactive(actor);
        if (this._actorSignals.length > 0)
            return;
        const surfaceContainer = actor.get_first_child?.();
        for (const parent of surfaceContainer ? [actor, surfaceContainer] : [actor]) {
            const id = parent.connect('child-added', (_p, child) => makeUnreactive(child));
            const entry = [parent, id, 0];
            entry[2] = parent.connect('destroy', () => {
                const idx = this._actorSignals.indexOf(entry);
                if (idx >= 0)
                    this._actorSignals.splice(idx, 1);
            });
            this._actorSignals.push(entry);
        }
    }

    _untrack() {
        this._stopWait();
        this._clearActorSignals();
        if (this._videoWin) {
            for (const id of this._videoWinSignals) {
                try {
                    this._videoWin.disconnect(id);
                } catch (_e) {}
            }
        }
        this._videoWin = null;
        this._videoWinSignals = [];
        this._onVideoSurfaceReady(null, null);
    }

    _maybeTrack(win) {
        if (!win)
            return;
        if (isLuminaVideo(win)) {
            this._attach(win);
            return;
        }
        const check = () => {
            if (!isLuminaVideo(win))
                return;
            try {
                win.disconnect(c1);
                win.disconnect(c2);
                win.disconnect(c3);
            } catch (_e) {}
            this._attach(win);
        };
        const c1 = win.connect('notify::wm-class', check);
        const c2 = win.connect('notify::title', check);
        const c3 = win.connect('unmanaged', () => {
            try {
                win.disconnect(c1);
                win.disconnect(c2);
                win.disconnect(c3);
            } catch (_e) {}
        });
    }

    _attach(win) {
        if (this._videoWin === win)
            return;
        this._untrack();
        this._videoWin = win;
        win.stick();
        win.lower();

        const hideWin = () => this.repositionAndBind();
        this._videoWinSignals = [
            win.connect('notify::minimized', () => {
                if (this._reenteringHide)
                    return;
                const act = win.get_compositor_private();
                if (!act)
                    return;
                if ((hasContent(act) && !win.minimized) || (!hasContent(act) && win.minimized))
                    hideWin();
            }),
            win.connect_after('shown', hideWin),
            win.connect('focus', () => {
                const t = global.get_current_time();
                const next = global.display.get_tab_list(Meta.TabList.NORMAL_ALL, null)
                    .find(w => w !== win && !w.minimized);
                if (next)
                    next.activate(t);
                else
                    global.display.unset_input_focus(t);
            }),
            win.connect_after('raised', () => win.lower()),
            win.connect('unmanaged', () => this._untrack()),
        ];
        hideWin();
    }

    repositionWindow(targetMonitor = null, _slot = null) {
        const win = this._videoWin;
        if (!win)
            return null;
        const actor = win.get_compositor_private();
        if (!actor)
            return null;
        actor.opacity = 0;
        this._makeInputTransparent(actor);

        if (targetMonitor && typeof targetMonitor.index === 'number') {
            try {
                if (win.get_monitor?.() !== targetMonitor.index)
                    win.move_to_monitor?.(targetMonitor.index);
            } catch (_e) {}
        }

        // Mutter keeps updating a minimized Wayland window's DMA-BUF/Vulkan surface while
        // excluding it from window_group culling (cull_out), so overlapping opaque windows
        // NEVER punch clip_region holes into our Clutter.Clone! A window minimized before its
        // first frame never gets a buffer, so only minimize once hasContent(actor) is true.
        if (hasContent(actor)) {
            if (!win.minimized) {
                this._reenteringHide = true;
                try {
                    win.minimize();
                } finally {
                    this._reenteringHide = false;
                }
            }
        } else {
            if (win.minimized) {
                this._reenteringHide = true;
                try {
                    win.unminimize();
                } finally {
                    this._reenteringHide = false;
                }
            }
            win.lower();
        }
        return actor;
    }

    repositionAndBind(targetMonitor = null, slot = null) {
        const actor = this.repositionWindow(targetMonitor, slot);
        if (!actor)
            return;

        if (hasContent(actor)) {
            this._stopWait();
            this._onVideoSurfaceReady(this._videoWin, actor);
            return;
        }
        this._stopWait();
        this._videoWaitId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 180, () => {
            if (!this._videoWin || !actor) {
                this._videoWaitId = 0;
                return GLib.SOURCE_REMOVE;
            }
            if (!hasContent(actor))
                return GLib.SOURCE_CONTINUE;
            this._videoWaitId = 0;
            // Minimize immediately now that first frame is ready, then bind clone
            this.repositionWindow(targetMonitor, slot);
            this._onVideoSurfaceReady(this._videoWin, actor);
            return GLib.SOURCE_REMOVE;
        });
    }
}
