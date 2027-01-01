// LuminaDesk GNOME Top-Bar Status Menu
// Provides one-click access to GTK4/Libadwaita Settings, Next Photo, Toggle Video Sound,
// Swap Monitor Modes, and Pause / Resume Rotation.

import GObject from 'gi://GObject';
import St from 'gi://St';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

export const LuminaPanelButton = GObject.registerClass(
class LuminaPanelButton extends PanelMenu.Button {
    _init(actions) {
        super._init(0.0, 'LuminaDesk', false);
        this._actions = actions;
        this._paused = false;

        const box = new St.BoxLayout({style_class: 'panel-status-menu-box'});
        const icon = new St.Icon({
            icon_name: 'image-x-generic-symbolic',
            style_class: 'system-status-icon',
        });
        box.add_child(icon);
        this.add_child(box);

        this._headerItem = new PopupMenu.PopupMenuItem('LuminaDesk · Active', {reactive: false});
        this.menu.addMenuItem(this._headerItem);
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        const settingsItem = new PopupMenu.PopupMenuItem('Settings…');
        settingsItem.connect('activate', () => this._actions.openSettings());
        this.menu.addMenuItem(settingsItem);

        const nextItem = new PopupMenu.PopupMenuItem('Next Photo (All Monitors)');
        nextItem.connect('activate', () => this._actions.nextPhoto());
        this.menu.addMenuItem(nextItem);

        const soundItem = new PopupMenu.PopupMenuItem('Toggle Video Sound');
        soundItem.connect('activate', () => this._actions.toggleMute());
        this.menu.addMenuItem(soundItem);

        const swapItem = new PopupMenu.PopupMenuItem('Swap Monitor Modes');
        swapItem.connect('activate', () => this._actions.swapMonitors());
        this.menu.addMenuItem(swapItem);

        const pauseItem = new PopupMenu.PopupMenuItem('Pause Rotation');
        this._pauseItem = pauseItem;
        pauseItem.connect('activate', () => {
            this._paused = !this._paused;
            pauseItem.label.text = this._paused ? 'Resume Rotation' : 'Pause Rotation';
            this._headerItem.label.text = this._paused ? 'LuminaDesk · Paused' : 'LuminaDesk · Active';
            this._actions.togglePause();
        });
        this.menu.addMenuItem(pauseItem);
    }

    setStatusSummary(text) {
        if (this._headerItem && text)
            this._headerItem.label.text = text;
    }
});
