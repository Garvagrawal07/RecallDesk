# Doc-Finder Theme System Audit Report

## Overview
This report provides a detailed audit of the theme and toggle-changing functionality in the Doc-Finder application. The system is built on a combination of predefined theme presets and custom design configurations that can be saved and loaded.

## 1. Theme Architecture

### Core Components

**File: `src/doc_finder/design_config.py`**
- **`DesignConfig`** dataclass: Contains all customizable UI parameters grouped into:
  - **Font & Radius**: Font family, corner radius
  - **Typographic Sizes**: 9 size settings for titles, body text, tables, transcripts
  - **Layout Widths**: Sidebar width, inspector width, thumbnail visibility, transcript mode
  - **Light Mode Colors**: 8 color tokens (bg, panel, surface, text, muted, border, selected, accent_text)
  - **Dark Mode Colors**: 8 matching color tokens with "Dark Navy Slate" elevation
  - **Primary Brand Button**: Primary color and hover state

- **`THEME_PRESETS`** dictionary: 5 pre-built color schemes:
  1. **RecallDesk Blue (Default)** - Default blue accents (#2563EB)
  2. **Emerald Minimal** - Green accents (#059669)
  3. **Royal Violet** - Purple accents (#6D28D9)
  4. **Warm Editorial** - Orange accents (#D97706)
  5. **Graphite Neutral** - Gray accents (#2563EB, same as default)

- **Utility Functions**:
  - `apply_preset()`: Merges preset colors with existing config
  - `load_design_config()`: Loads saved config from SQLite, falls back to defaults
  - `save_design_config()`: Persists config to SQLite database
  - `reset_design_config()`: Resets to default settings

**File: `src/doc_finder/ui.py`**
- **`_THEME`**: Global theme token dictionary derived from `DesignConfig`
- **`_TREE_PALETTES`**: Color palettes specifically for tree view components
- **`_switch_theme(mode)`** method (line 3475): The central theme toggle that:
  - Normalizes mode to "Dark" or "Light"
  - Updates `self._current_theme` and `self.theme_var`
  - Persists to database via `db.set_setting("ui_theme", norm)`
  - Calls `ctk.set_appearance_mode(norm)` for CTk appearance
  - Rebuilds main UI via `_rebuild_main_ui()`
  - Notifies Design Studio and Settings dialog windows to refresh

## 2. Theme Toggle Mechanism

### User-Accessible Theme Switching

**Primary Toggle: Settings Dialog**
- Located in `SettingsDialog` class (line 1655)
- Accessible via: `Ctrl+U` or `Ctrl+Shift+U` or Settings button in sidebar
- UI element: `ctk.CTkSegmentedButton` with values ["Dark", "Light"]
- Variable bound to: `master.theme_var`
- Command: `master._switch_theme`
- Also includes: "Open Live UI / UX Customizer" button

**Secondary Toggle: Design Studio**
- Accessible via: `Ctrl+U` or `Ctrl+Shift+U` 
- Or via: Settings → "Open Live UI / UX Customizer..."
- Contains its own Dark/Light segmented button at top
- When switched, calls `master._switch_theme(mode)` and refreshes its own interface

**Keyboard Shortcuts:**
- `Ctrl+U`: Open Design Studio (which has theme toggle)
- `Ctrl+Shift+U`: Open Design Studio (alternate)

### How the Toggle Works Internally

1. User selects "Dark" or "Light" in segmented button
2. `_switch_theme(mode)` is called with the selected mode
3. Mode is normalized: if starts with "d" → "Dark", otherwise → "Light"
4. `self._current_theme` is updated to the normalized value
5. Theme setting is saved to SQLite database: `db.set_setting("ui_theme", norm)`
6. `ctk.set_appearance_mode(norm)` changes the CTk library's appearance
7. `_rebuild_main_ui()` is called to rebuild the entire UI with new theme colors
8. Any open Design Studio or Settings dialogs are notified to refresh their UI elements

## 3. Theme Preset System

### How Presets Work

When a user selects a theme preset in the Design Studio:

1. User opens Design Studio (`Ctrl+U`)
2. Selects from 5 preset options in the "Colors" tab
3. `_on_preset_selected(preset_name)` is called
4. `apply_preset()` merges the preset colors with the current design config
5. `master_app.apply_design_live()` applies the updated config instantly
6. Theme colors are updated across all UI components

### Preset Details

| Preset Name | Light BG | Dark BG | Primary Color |
|-------------|----------|---------|---------------|
| RecallDesk Blue (Default) | #FFFFFF | #0B1120 | #2563EB |
| Emerald Minimal | #FFFFFF | #0B1613 | #059669 |
| Royal Violet | #FFFFFF | #110F1D | #6D28D9 |
| Warm Editorial | #FCFBF7 | #161411 | #D97706 |
| Graphite Neutral | #FFFFFF | #111113 | #2563EB |

**Note**: "Graphite Neutral" uses the same primary color as the default, but has different muted text and surface colors.

## 4. Custom Color Editing

### User Can Customize Individual Colors

In the Design Studio's "Colors" tab, users can:
1. Click on any color token (bg, panel, surface, text, muted, primary_color, selected, accent_text, border)
2. Use color picker to select custom hex color
3. The selected color is applied immediately to the live preview
4. Changes can be saved via "Save Design" button

**Color tokens that can be customized:**
- `bg` - Main background
- `panel` - Sidebar & panels
- `surface` - Input & card fill
- `text` - Primary text
- `muted` - Secondary/muted text
- `primary_color` - Primary accent & buttons
- `selected` - Selected row/highlight
- `accent_text` - Highlight text
- `border` - Borders & dividers

### Custom Color Persistence

- Custom colors are stored in the `DesignConfig` dataclass
- Saved to SQLite database via `save_design_config()`
- Restored on next app launch via `load_design_config()`

## 5. Layout & Font Customization

### Additional Customizable Parameters

Beyond colors, users can also adjust:

**Font Sizes (via sliders in Design Studio):**
- Table row size (6-20px)
- Table row height (28-56px)
- Table head size (6-16px)
- Transcript/description size (6-16px)
- App & item titles (16-32px)
- Search & modal body (13-22px)
- Sidebar & action buttons (12-18px)
- Captions & metadata (11-16px)

**Layout Options:**
- Left sidebar width (180-280px)
- Right detail panel width (260-480px)
- Corner roundness (2-16px)
- Thumbnail banner show/hide toggle
- Transcript section visibility (Auto/Hide/Always)

## 6. Theme Initialization & Persistence

### On App Startup

1. Load saved design config from SQLite: `load_design_config(db)`
2. Get saved UI theme from database: `self.db.get_setting("ui_theme", "Dark")`
3. If not "Dark" or "Light", default to "Dark"
4. Set `self._current_theme` and `self.theme_var`
5. Call `ctk.set_appearance_mode(saved_theme)`
6. Apply design tokens: `_sync_design_tokens()`

### Persistence Mechanism

- **UI Theme** (`ui_theme`): Stored as "Dark" or "Light" string in SQLite
- **Design Configuration** (`custom_ui_design_v1`): Full JSON of `DesignConfig` dataclass in SQLite
- Both persist across app launches

## 7. Audit Findings & Recommendations

### ✅ What's Working Well

1. **Theme Toggle Functionality**: The Dark/Light toggle in Settings works correctly and persists across sessions
2. **5 Theme Presets**: All 5 presets apply correctly with appropriate color schemes
3. **Custom Color Editing**: Users can individually customize 9 color tokens with instant preview
4. **Layout Customization**: All layout parameters (sizes, widths, rounding) are adjustable
5. **Persistence**: Both theme mode and custom designs are saved to database and restored on restart

### ⚠️ Areas for Improvement

1. **Preset Naming**: "RecallDesk Blue (Default)" has parentheses in the name which may cause UI display issues; consider renaming to just "Blue Default" or "Default Blue"

2. **Graphite Neutral Duplicate**: This preset uses the same primary color (#2563EB) as the default "RecallDesk Blue (Default)" - consider whether this is intentional or if it should have distinct branding

3. **Transcript Mode Confusion**: The transcript_mode has 3 states ("auto", "always", "hide") but the UI toggle maps these to ("Auto (Hide Empty)", "Always Show", "Always Hide") - ensure user understanding is clear

4. **Default Font Family**: The default font family is "Auto (Figtree / Segoe UI)" which auto-detects available fonts. Consider documenting which font takes precedence

5. **Color Picker Range**: The color picker in Design Studio doesn't validate contrast ratios - users could select colors that are hard to read against backgrounds

6. **No "Reset All" from UI**: While there's a "Reset Default" button in Design Studio, it's not immediately obvious; consider adding a clearer reset option

### 📋 Suggested Enhancements

1. **Add "High Contrast" Theme**: A third mode beyond Dark/Light for accessibility
2. **Theme Import/Export**: Allow users to share custom theme configurations
3. **Live Preview Better**: The Design Studio already has live preview, but could add side-by-side comparison
4. **Quick Theme Shortcuts**: Add keyboard shortcuts for quick theme switching (e.g., `Ctrl+1` for Dark, `Ctrl+2` for Light)
5. **Theme Preview in Settings**: Show a small preview of current theme in the Settings dialog
6. **Mobile Theme Support**: Ensure theme toggling works correctly if app is ever used on mobile devices

## 8. Quick Reference: How to Change Themes

### To Toggle Between Dark and Light:
1. Press `Ctrl+U` to open Design Studio
2. Or: Go to Settings (via sidebar button or `Ctrl+U` then close Design Studio)
3. In Settings, click the "Color theme" segmented button
4. Select "Dark" or "Light"
5. Changes apply instantly

### To Apply a Theme Preset:
1. Press `Ctrl+U` to open Design Studio
2. Go to "Colors" tab
3. Select preset from the dropdown: "RecallDesk Blue (Default)", "Emerald Minimal", "Royal Violet", "Warm Editorial", or "Graphite Neutral"
4. Click "Save Design" to persist

### To Customize Individual Colors:
1. Press `Ctrl+U` to open Design Studio
2. Go to "Colors" tab
3. Click the "Pick" button next to any color token
4. Select custom hex color using the color picker
5. Click "Save Design" to persist

### To Reset to Defaults:
1. Press `Ctrl+U` to open Design Studio
2. Click "Reset Default" button
3. All colors, fonts, and layouts return to default values

---
*Report generated on 2026-12-23 for the Doc-Finder application theme system audit.*