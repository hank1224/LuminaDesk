# LuminaDesk v2.0 Design & Interaction Safety Rails (`DESIGN.md`)

> **Status**: First-Party Canonical Design Constitution (Windows 11 / Linux GNOME / macOS Apple Silicon).  
> **Companion Specs**: Color, HDR/SDR calibration, and `HDR` badge invariants live in [docs/hdr-sdr-spec.md](hdr-sdr-spec.md). Grid math, JSON contracts, and workspace paths live in [docs/specs/v2-modular-widgets.md](specs/v2-modular-widgets.md).

---

## 1. Aesthetic Thesis — "A Quiet Wall of Returning Memories"

LuminaDesk is **an ambient desktop companion, never a marketing landing page or a noisy cockpit dashboard**.

- **Photos are the sole protagonist.** Every Liquid Glass widget exists to sit quietly beside the user's memories without stealing visual gravity.
- **Presence without demand.** Widgets whisper when everything is normal and raise their voice (accent / warning / critical pill) **only** when something genuinely changed or needs care.
- **Zero visual slop.** No neon gradients, no decorative pulsing loops, no redundant uppercase chrome ("CLOCK" printed above `18:11`), and no harsh crimson error boxes that shatter the mood of a personal photograph.

---

## 2. Structural Safety Rails (Built Into the Core Renderer)

These guardrails are enforced at the engine level across Windows (`widget_renderer.py` + `luminadesk.hlsl`), Linux (Cairo/Pango + `shaders.js`), and macOS (CoreGraphics/CoreText + `NSGlassEffectView`), so both built-in cards and Coding-Agent-authored custom widgets inherit a high visual floor automatically.

### 2.1 Card Information Density Budget

| Size Family | Grid Span | Max Primary Signals | Max Body Blocks | Layout Intent |
| :--- | :---: | :---: | :---: | :--- |
| `small` | `1 × 1` | 1 hero value | 1–2 | Single glanceable pulse (time, temp, single metric) |
| `medium` | `2 × 1` | 1–2 metrics or 2–3 KV rows | 2 | Compact companion strip (weather, clock, network, now playing, photo info) |
| `large` | `2 × 2` | 2 primary + 1 trend/list | 3–4 | Rich balanced overview (e.g., System telemetry + 60s sparkline + GPU/VRAM) |
| `extraLarge` | `4 × 2` | 3–4 grouped columns or 1 wide chart | 4 | Wide dashboard or Track B custom visualization |

### 2.2 Optical Balance, Concentric Radii & Vibrancy Over Glass
1. **Optical Vertical Centering (~44% center)**: When a card's measured content height is noticeably shorter than the card height (common in `CLOCK`, `NOW PLAYING`, `ETHERNET`, or sparse custom cards), the renderer vertically centers body blocks slightly above geometric center (`~44%` top bias) rather than pinning everything awkwardly into the top-left corner.
2. **Concentric Corner Radius**: Inner rounded controls (buttons, inner pills, inset image frames) follow Apple's concentric rule:
   ```text
   R_inner = clamp(R_outer - pad * 0.55, 8pt, btn_h * 0.5)
   ```
3. **Vibrancy & Minimum Legible Scale Over Glass**: Never render faint thin gray text over translucent glass. Secondary labels keep minimum `>= 12.5 pt` (scaled) with high luminance alpha (`>= 0.84` on muted labels, `1.0` on primary values) backed by the shader's per-card linear-luminance WCAG AA floor (`>= 4.5:1` across `regular`, `clear`, and `frosted`).
4. **Hero Typography Discipline**:
   - Large numerals (`CLOCK`, hero temperatures) use tight optical spacing and generous scale (`48–60 pt` at 1.0x when solo) — drop redundant headers (`CLOCK`) and low-value metadata (such as repeating the current year under the time).
   - Never use flat, jagged 1px polylines for sparklines; render smooth anti-aliased strokes with a subtle translucent gradient fill (`<= 18%` peak alpha) so data curves read like soft glass light.

### 2.3 Quiet Signal Discipline (Zero Nominal Noise)
- **No badges for "nothing is wrong".** Built-in and custom cards MUST omit status pills when everything is nominal (`NORMAL`, `ONLINE`, `OK`, `IDLE`).
- **Reserve pills for real state changes**: `HIGH`, `CRITICAL`, `OFFLINE`, `HDR`, `PLAYING`, `PAUSED`, `STALE`, or `ORIGINAL` / `CACHED` / `STREAM` / `DL xx%` on macOS.

### 2.4 Honest Affordances (Norman Signifiers)
- **Interactive-only hover & press**: Pure display cards (`CLOCK`, `WEATHER`, `SYSTEM`, `NETWORK`) with no `on_click` and no `action_row` MUST NOT lift, scale, or animate on cursor hover. Only genuinely clickable cards and buttons respond to hover and press.
- **Instant pointer-down feedback**: Action buttons respond on pointer-down (`pressed` state with subtle inward tone/scale), commit on pointer-up inside bounds, and cancel cleanly if the pointer drags away.
- **Context-aware actions**: Never render a clickable button whose target capability is currently absent. Example: `builtin.photo_info` shows `Sound Off` / `Sound On` **only** when an audible video is active; on static photos it switches to a real, useful control (`Pause` / `Resume`) alongside `Next Memory`.
- **Comfortable Fitts targets**: Action buttons maintain `>= 34 pt` height with `>= 10 pt` gap between sibling buttons.

---

## 3. Quiet Desktop Motion Budget

Because LuminaDesk lives behind the user's daily work for hours at a time, motion must be **far more restrained than a regular app**.

| Interaction | Motion Decision | Exact Physics / Parameters | Purpose |
| :--- | :--- | :--- | :--- |
| Passive card hover | **No motion** | Static (subtle glass specular only if interactive) | Avoid false affordance & peripheral distraction |
| Interactive button press | Snappy subtle press | Instant pointer-down visual state + `scale ~0.985` | Confirm input immediately |
| Layout change / Grid reflow (`layout.json` reload) | **Critically damped spring** | Independent `X, Y, W, H` springs: `damping_ratio = 1.0`, `response ≈ 0.38s` (`stiffness = 260, damping = 32.2`, zero overshoot) | Spatial consistency — cards glide gently to new slots instead of teleporting |
| Widget enter / exit | Subtle materialize | Enter from `scale(0.96) + opacity 0 → 1` (never `scale(0)`); exit smoothly to `opacity 0` | Natural presence without pop-in shock |
| Photo Wall crossfade | Slow calm dissolve | `crossfade_ms` (default `1400 ms`), ease-out quint, gentle stagger | Returning memories, never slideshow jarring |
| Reduced Motion (`SPI_GETCLIENTAREAANIMATION = 0` / OS Reduce Motion) | **Mandatory downgrade** | Snap position/size immediately; keep only short gentle opacity crossfade; disable decorative offsets | Vestibular safety |
| Fullscreen app / lock screen / occluded monitor | **Hard pause** | Freeze GPU render loop & timers (`0%` active animation) | Zero distraction & zero resource waste |

---

## 4. Caring States & Non-Blaming Microcopy

Technical correctness is the floor; emotional legibility is the ceiling.

| State | Behavior | Copy Tone | Never Write |
| :--- | :--- | :--- | :--- |
| **Loading (initial)** | Calm skeleton/placeholder; keep card footprint stable | `"Gathering metrics"`, `"Checking weather"` | `"Loading..."`, `"null"`, `"NaN"` |
| **Empty (valid)** | Invitational & serene; explain what belongs here | `"Music appears here when playing"` | `"No data found"`, `"Empty"` |
| **Transient Error** | **Keep last known good data** (`status: "stale"`) with quiet muted hint; do NOT wipe the card | `"Updated 12m ago · retrying"` | `"ERROR 500"`, `"Fetch failed!"` |
| **Unavailable / Config Error** | Soft muted card (never loud crimson box); own the issue calmly with one clear next step | `"Waiting for image · check path in widget.json"` | `"Image Rejected"`, `"Invalid user input"` |
| **Layout Edit** | Instant preview + **1-click Undo**; never nag with `"Are you sure?"` modals for reversible edits | `"Layout updated · Undo available"` | `"Are you sure you want to save?"` |

---

## 5. Track B (`custom_image`) Design Token Injection

Whenever the Widget Runtime invokes an external `command` script, it injects read-only environment variables describing the target card's exact geometry and live adaptive palette so custom charts/diagrams blend seamlessly into Apple Liquid Glass:

| Environment Variable | Example Value | Meaning |
| :--- | :--- | :--- |
| `LUMINADESK_CARD_W` | `460` | Card physical width in pixels |
| `LUMINADESK_CARD_H` | `215` | Card physical height in pixels |
| `LUMINADESK_SCALE` | `1.25` | Monitor DPI backing scale |
| `LUMINADESK_CORNER_RADIUS` | `28` | Card outer corner radius in physical px |
| `LUMINADESK_SAFE_PAD` | `22` | Recommended minimum inner breathing margin (px) |
| `LUMINADESK_THEME_MODE` | `dark` / `light` | Live adaptive theme polarity |
| `LUMINADESK_COLOR_TEXT` | `#FFFFFF` | Primary foreground hex |
| `LUMINADESK_COLOR_MUTED` | `#CFD7DD` | Secondary metadata hex |
| `LUMINADESK_COLOR_ACCENT` | `#FF83AB` | Live Material You accent hex extracted from current photos |
| `LUMINADESK_COLOR_WARNING` | `#FFCF70` | Soft warning hex |
| `LUMINADESK_COLOR_CRITICAL` | `#FF667D` | Soft critical hex |

**Track B Visual Rule**: Render on a **fully transparent background (`RGBA(0,0,0,0)`)** using `LUMINADESK_SAFE_PAD` margins and the injected palette (soft translucent tints rather than saturated primary colors) so the GPU Liquid Glass shader remains visible behind your graphics.
