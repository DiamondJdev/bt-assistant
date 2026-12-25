# BT Mac 11 tokens and components

`tokens.css` holds the values and `design-system.html` draws every component from them. When a screen mockup disagrees with this file, this file wins: the mockups were built before the values were consolidated. Home is the exception: its mockups win.

## Color

Dark only. In SwiftUI, add these to an asset catalog (single dark appearance) and expose them as `Color` statics, for example `Color.btPanel`.

| Token | Hex | Use | SwiftUI |
| --- | --- | --- | --- |
| bar | #0B0B0A | Title bar, menu bar extra | `.btBar` (also `.toolbarBackground`) |
| ground | #0F0F0E | Window background | `.btGround` |
| panel | #141413 | Grouped lists, cards, sheets, side panels | `.btPanel` |
| raise | #1A1917 | Inputs, menus, selected rows, cards inside bubbles | `.btRaise` |
| bubble | #262522 | BT message bubble, hover on raise | `.btBubble` |
| line | #252420 | Hairlines between rows | `.btLine` (1pt `Divider` tint) |
| edge | #33312C | Control, card and composer borders | `.btEdge` |
| strong | #57554F | Unchecked checkbox, switch track off | `.btStrong` |
| ink | #F2EFE8 | Primary text, the owner's bubble | `.btInk` (`.foregroundStyle` primary) |
| muted | #8C897F | Secondary text: 5.5:1 on ground, 5.3:1 on panel | `.btMuted` |
| muted-b | #95928A | Secondary text inside a BT bubble (4.9:1) | `.btMutedOnBubble` |
| act | #3D6BFF | Pressable only: switch on, focus ring, selection, icons | `.btAct` (app `tint`) |
| act-fill | #3866F7 | Primary button fill, white label 4.8:1 | `.btActFill` |
| act-hover | #2E5AE8 | Primary button hover; darker than act-fill so white text stays at 5.6:1 | `.btActHover` |
| warn | #E9A53B | Needs attention, stale, time sensitive | `.btWarn` |
| ok | #5FBF7F | Ready, done, connected | `.btOk` |
| danger | #F0625A | Icon and outline while the pointer is on an icon that deletes | `.btDanger` |
| suggest | #7D7A73 | BT proposal: dashed stroke over a hatch | `.btSuggest` |

Rules:
- Cobalt is never small text on dark (4.3:1). Links use ink with an underline.
- Plain muted is 4.4:1 on a bubble, so text inside bubbles uses muted-b.
- No gradients except the suggestion hatch.

## Type

Bricolage Grotesque, bundled with the app. Each size is tied to a macOS text style with `Font.custom("BricolageGrotesque", size:relativeTo:)`, so it follows the system text size setting. Numerals use `wdth 75, opsz 96` through a variable-font descriptor.

| Token | Size / weight | Use | relativeTo |
| --- | --- | --- | --- |
| hero | 96 / bold | Focus timer | `.largeTitle` |
| display | 56 / bold | Home lead numerals | `.largeTitle` |
| stat | 34 / bold | Stat numerals | `.largeTitle` |
| large | 26 / bold | Project name on detail | `.largeTitle` |
| title | 22 / bold | Page and window titles | `.title` |
| head | 17 / bold | List item names, card titles | `.title3` |
| read | 15 / regular | Chat, bubbles, briefing | `.body` |
| body | 14 / regular | Rows, forms, controls | `.body` |
| meta | 13 / medium | Secondary lines, buttons, chips | `.callout` |
| small | 12 / medium | Timestamps, tags, footnotes | `.footnote` |
| axis | 11 / medium | Chart and calendar axis labels only | `.caption` |

Use tabular numerals everywhere (`.monospacedDigit()`).

## Spacing, radius, motion

- **Spacing:** a 4pt grid: 4, 8, 12, 16, 20, 24, 32, 48. Rows are at least 44pt tall; project rows are 72pt.
- **Radius:**
  - s 6: tags, checkboxes
  - m 8: buttons, inputs, menus, tabs
  - l 12: grouped lists, cards, popovers, sheets
  - xl 20: bubbles, composer

  Decision cards use 14. Use `.continuous` corners.
- **Motion:** controls take 150ms and popovers and sheets 200ms, both `.easeOut`. Check `accessibilityReduceMotion` and use no animation when it's on.
- **Shadow:** popovers and sheets only: black at 50%, radius 40, y 16.

## Components

| Component | Spec | SwiftUI |
| --- | --- | --- |
| Primary button | Height 30, radius m, act-fill, 13 semibold white. One per view. | `Button` with a custom `ButtonStyle` |
| Secondary button | Raise fill, edge border | Same style, secondary variant |
| Flat button | No fill until hover. Used inside cards. | `.buttonStyle(.borderless)` plus hover fill |
| Ghost action | Muted 13 semibold, icon optional ("3 replies", Undo) | `.buttonStyle(.plain)` |
| Tabs (top bar) | Pills, raise fill when selected, count badge | Custom view in the unified toolbar |
| Segmented | Raise track, bubble fill on the selected segment | `Picker(...).pickerStyle(.segmented)`, tinted |
| Filter chip | Capsule. Selected is ink on ground; count at 75% opacity. | Custom toggle style |
| Switch | 36×21. Act when on, strong when off. Settings that apply at once. | `Toggle(...).toggleStyle(.switch).tint(.btAct)` |
| Checkbox | 17, radius 5. Ink fill when checked. Picking items in a card before confirming. | `Toggle(...).toggleStyle(.checkbox)` or a custom style |
| Menu | Raise fill, edge border, up-down chevron | `Picker(...).pickerStyle(.menu)` |
| Search field | 32 tall, line border, act border on focus | `.searchable` or a custom `TextField` |
| Tag | Radius s, small 12 semibold. Filled when a deadline is within 48h; amber for time sensitive. | Custom view |
| Status pill | Dot plus label in ok or warn | `Label` with a `Circle` |
| Grouped list | Panel fill, line border, radius l, hairlines between rows, controls on the right | `Form { }.formStyle(.grouped)` with the background hidden and redrawn, or a `List` with `.listStyle(.inset)` |
| Project status mark | 10pt circle. Building filled, Exploring half, Spark dashed, Paused muted outline. | `Circle` with a `strokeBorder` style |
| BT suggestion | Dashed suggest stroke 1.5, hatch fill, radius l | `RoundedRectangle` with `StrokeStyle(dash:)` over an `ImagePaint` hatch |
| BT bubble | Bubble fill, radius xl, read 15, max about 620pt | Custom view |
| Owner's bubble | Ink fill, ground text, read 15 medium, right-aligned | Custom view |
| Result bubble | BT bubble with an ok, warn or clock icon, plus Undo or Retry | Custom view |
| Time label | Centered, small 12, only after a 30-minute gap | Custom view |
| Decision card | Radius 14, raise fill inside a bubble; footer on panel with "N of M selected", Decline, Ask questions and Accept N | Custom view |
| Composer | Panel box, edge border, radius 14; tray tucked under it with model chip, effort chip and context meter | `TextEditor` plus a custom tray |
| Popover | Raise fill, edge border, radius l, shadow, menu rows highlight in act-fill | `.popover` or `Menu` |
| Toast | Raise fill, edge border, icon and optional Undo; bottom center; dismisses itself after 4s | Overlay view |
| Reply window | Sheet over a 60% black scrim. Document on the left, about 440pt chat on the right; chat only when there's no document. | `.sheet` with a custom size, or an overlay |
| Settings window | Sidebar with icons, grouped forms on the right, amber dot for attention | `Settings { NavigationSplitView { } }` |
| Notification | Standard macOS banner. Buttons only for yes/no decisions. | `UNNotificationCategory` actions, `.timeSensitive` interruption level |
