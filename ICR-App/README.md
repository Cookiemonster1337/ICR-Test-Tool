# ICR/TPR Analysis App (Standalone)

A standalone Dash app for analyzing **interconnect contact resistance (ICR)**, **through-plane resistance (TPR)** and, optionally, **bulk resistance measured with a needle** from fuel-cell measurement files. It is a self-contained version of the `/icr-plot` page of the main Corrosion-Data-Hub web app — same layout, same functionality — but **without any login or database required**.

## Starting the app

### Windows app (no Python needed)

1. Download `ICR-TPR-Analysis-<version>-windows.zip`: from the repository's **Releases** page, or for any build from the **Actions** tab → *Build Windows app* → a run → *Artifacts*.
2. Unzip the whole folder (not inside the zip) and double-click **`ICR-TPR-Analysis.exe`**.
3. A console window opens and the app opens in the default browser. Keep the console open while working; closing it stops the app.

On the first start Windows may show *"Windows protected your PC"* because the program is not code-signed: click *More info* → *Run anyway*. The `README.txt` inside the zip explains this for end users.

### From source (Python)

From the repository root:

```powershell
.venv\Scripts\python.exe ICR-App\app.py
```

The app opens **http://127.0.0.1:8051** in your browser. If 8051 is taken it uses the next free port (8052, …) and prints the address in the console. (The main web app runs on port 8050, so both can run at the same time.)

Optional environment variables: `ICR_PORT` (use exactly this port), `ICR_NO_BROWSER=1` (do not open the browser), `ICR_PROJECTS_DIR` (see [Projects](#projects)).

### Building the Windows app

The GitHub Actions workflow `.github/workflows/build-windows.yml` builds the app on Windows whenever the app changes, starts it once as a smoke test and uploads the zip as a run artifact (kept 30 days). To publish a version for colleagues, push a tag:

```powershell
git tag v1.0.0
git push origin v1.0.0
```

This creates a GitHub release `v1.0.0` with the zip attached. The workflow can also be started by hand with *Run workflow* on the Actions tab.

To build locally on Windows instead:

```powershell
.venv\Scripts\pip.exe install -r requirements.txt "pyinstaller>=6.10"
.venv\Scripts\pyinstaller.exe ICR-App\ICR-TPR-Analysis.spec --noconfirm
```

The result is `dist\ICR-TPR-Analysis\` (the `.exe` plus an `_internal` folder; hand out the whole folder). The build recipe is `ICR-App/ICR-TPR-Analysis.spec`; it bundles the `assets` folder (theme, Montserrat fonts, icon).

## Data format

All input files are the measurement exports in the original instrument format:

- Plain-text, **tab-separated**, encoded **cp1252**, with **decimal commas** (e.g. `4,150`).
- Required columns: `I_act/ mA`, `p_sample_act / bar`, `measuring area / cm2`.
- For automatic folder import, files must additionally contain `date` and `time` columns (used to match measurements to GDL-correction files).
- The file's `measuring area / cm2` value is shown on each series card for reference. All calculations use the **Measurement area** from Analysis Options (default **4.15 cm²**).

The app computes **GDL-corrected specific contact resistance** (ICR) by subtracting the gas-diffusion-layer baseline measured before and after each measurement. It also computes **TPR** (through-plane resistance = Total Resistance − GDL correction) and, in needle mode, the **Bulk Resistance** from the needle measurement, optionally with **thermal correction**.

## Calculations

With voltages U in mV, the current I in mA and the **Measurement area** A from Analysis Options (U / I is in Ω, × 1000 gives mΩ):

| Quantity | Formula | Unit |
|---|---|---|
| Total Resistance | `R_total = U_total / I · A` | mΩ·cm² |
| GDL correction | `R_GDL = mean(U_total / I)` over the GDL files before and after the measurement, `· A` | mΩ·cm² |
| TPR | `R_TPR = R_total − R_GDL` | mΩ·cm² |
| Bulk Resistance (needle mode) | `R_bulk = U_needle / I · A` | mΩ·cm² |
| ICR | `ICR = (R_total − R_GDL − R_bulk) / 2` | mΩ·cm² |

- `R_bulk` in the ICR formula is the measured needle value in needle mode, or the **Fixed Bulk Resistance** when that is switched on (it then replaces the needle value), or 0 when neither applies.
- With **Thermal Correction = yes**, the thermally corrected voltages (`U_total_th`, `U_needle_th`) are used everywhere instead of the raw ones (`U_total raw`, `U_needle raw`), including for the GDL correction and the GDL Resistance plots.
- Each measurement point is matched to the GDL value at the same pressure (rounded to 1 bar). Without the needle, the current must also match, rounded to the nearest 100 mA, so small current drift does not drop points.
- Each point is calculated first; the plotted value is the mean of all points at a pressure, and the error bar is their standard deviation.

## Dashboard overview

### Header
- App title "ICR/TPR Analysis" and two toggles (top right, both persisted across sessions):
  - **Laptop** — the layout is optimized for 24-inch screens (1920 px wide) by default. Laptop switches to a compact layout for 13-inch screens (about 1280–1440 px wide) and sets the *Standard* plot sizes to 580 × 435 px so each plot pair still fits side by side; the plots are redrawn immediately. Switching back restores 800 × 600 px.
  - **Dark mode**.

### Projects
Save the current setup and reopen it after restarting the app (top panel):
- **Save project** — enter a name and click *Save project*. A project contains the imported files (GDL and measurement data are embedded, so the original files are not needed later), groups, averages, separators, all **Trace Options** (names, colors, line styles, cycles/currents, …), **GDL Options**, **Plot Options** and **Analysis Options**. Saving again under the same name updates the project. *Laptop* and *Dark mode* are screen preferences and are not stored in projects.
- **Load project** — pick a project from *Saved projects* (newest first, with the save date) and click *Load project*. The plots are redrawn with the saved settings.
- **Delete** — removes the selected project file after a confirmation.

Projects are stored as `<name>.icrproject.json` files in `Documents/ICR-TPR Projects` in your user folder (or your home folder if there is no *Documents* folder); the panel shows the exact path. Set the environment variable `ICR_PROJECTS_DIR` to use a different folder, e.g. a shared network drive.

### Analysis Options
Located directly above the plots (below Plot Options). All calculation inputs in one panel:
- **Bulk Resistance (Needle): yes / no** — enables the needle-based bulk-resistance analysis and all Bulk Resistance plots (default: *no*).
- **Thermal Correction: yes / no** — *yes* uses the thermally corrected voltages (`U_total_th`, `U_needle_th`), *no* the raw ones (`U_total raw`, `U_needle raw`), for every value: Total Resistance, GDL correction, TPR, Bulk Resistance, ICR and the GDL Resistance plots (default: *yes*).
- **Bar pressure** — the pressure value extracted for the bar plots.
- **Measurement area [cm²]** — the area every specific resistance is multiplied by: Total Resistance, TPR, Bulk Resistance and ICR (default 4.15 cm²).
- **Fixed Bulk Resistance [mΩ·cm²]** — togglable via an *on* checkbox (the value input is disabled when off). Bulk Resistance (Needle) = no: **on** by default — ICR is corrected by this value ÷2 (Total Resistance and TPR are never bulk-corrected). Bulk Resistance (Needle) = yes: **off** by default; when switched on, the entered value **replaces the measured needle bulk resistance** for the ICR correction (the needle voltage is no longer subtracted from the stack resistance; the fixed value is applied as ÷2 instead), while the Bulk Resistance plots keep showing the measured needle values. The checkbox resets to its per-mode default whenever the Bulk Resistance (Needle) mode is switched.

### Import
Two ways to bring data in, side by side:

**Left — Drag and Drop Import (Manual)**
1. Type a group name (e.g. `sample_set_01`) and click **Add group**.
2. Each group card accepts up to three uploads:
   - **GDL before** — GDL-correction measurement taken *before* the sample measurement
   - **GDL after** — GDL-correction measurement taken *after*
   - **Measurements** — one or more ICR measurements
3. **Clear all** removes all groups and uploads.

The group cards (groups and their text filenames) are **hidden by default** to keep the app tidy. A summary line shows how many groups and measurements are loaded; click **Show imported measurements** to expand the cards and review or adjust the files, and **Hide imported measurements** to collapse them again. The expanded state persists across imports.

**Right — Folder Import (Auto)**
1. Enter a folder path accessible to the server, containing:
   ```
   <folder>/
     measurements/      *.txt measurement files
     gdl-correction/    *.txt GDL-correction files
   ```
2. Click **Scan folder** — the app reads the timestamp range of every file and automatically pairs each measurement with the GDL file **before** and the GDL file **after** it in time.
3. Select measurements (or **Select all**), then **Import selected measurements**. Each imported measurement becomes a group with its matched GDL files filled in automatically.

After the import, only a short summary is shown (e.g. *"Imported 20 measurements"* — plus skipped/already-imported counts). The per-file feedback ("Imported … into group …: before → after") is **hidden by default**; click **Show import details** to review it, **Hide import details** to collapse it again.

### Average measurements
Create an averaged series from several existing measurements: enter a name, pick the member measurements, and click **Create average**. Each measurement contributes equally at each pressure; error bars show the standard deviation between measurements.

### Plot Options
- **Color scheme** and **Legend position**
- **Y-axis** range (auto / manual Y min / Y max)
- Line-plot preset (*Standard*: 800 × 600, or 580 × 435 in Laptop mode; *Large*: 1400 × 800) and **Line plot (W × H)** size
- Bar-plot preset, **bar spacing**, bar values/error display, and **Bar plot (W × H)** size
- **Hide graph titles** (titles are shown as headers above the plots by default)

### Trace Options
Per-measurement styling cards. Each card shows `filename (GDL correction: before → after) [measurement area: xy cm²]` and lets you set **name, cycles used for the ICR / bulk-resistance analysis, currents for the analysis, color, line style, line width, opacity, bar pattern**, and drag handles to reorder traces.

### GDL Options (hidden by default)
Directly below Trace Options, collapsed behind a **Show GDL Options** button (a summary line shows how many groups have GDL files). Unfold it to get per-group GDL cards — one card per group with both GDL files — showing the BoT/EoT filenames and letting you:
- **Name** — rename the group; the new label is used in the GDL bar plot.
- **Plot in GDL plots** — tick/untick to include or exclude the group from the GDL line and bar plots.
- **BoT color / EoT color** — pick the colors of the GDL traces and bars per group.

Click **Update Plot** to apply the changes.

### Cycle measurement (optional)
Select a specific measurement to inspect its individual cycles: **ICR by cycle** and **ICR by current** sit side by side; in needle mode **Bulk Resistance by cycle** and **Bulk Resistance by current** form a second pair below them. Cycle and current selection dropdowns drive the plots.

## Output plots

Plots are always shown in pairs (line plot | bar plot, *by cycle* | *by current*). If a size larger than the screen is chosen, the pair scrolls sideways instead of breaking apart.

| Plot | Contents |
|---|---|
| **ICR vs. Pressure** | GDL-corrected specific ICR per measurement (line plot with error bars); labeled **ICR (bulk corr.)** when a bulk-resistance correction (needle or fixed value) is applied |
| **ICR @ X bar** | ICR at the selected bar pressure (bar chart) |
| **Total Resistance** | Measured total resistance (voltage / current, specific in mΩ·cm²) vs. pressure (line plot) |
| **Total Resistance @ X bar** | Total resistance at the selected bar pressure (bar chart) |
| **TPR vs. Pressure** | Through-plane resistance = Total Resistance − GDL correction, `R_TPR = R_total − R_gdl · area` (line plot) |
| **TPR @ X bar** | TPR at the selected bar pressure (bar chart) |
| **Bulk Resistance vs. Pressure** | Needle bulk resistance vs. pressure (line plot, needle mode only) |
| **Bulk Resistance** | Overall bulk-resistance comparison (bar chart, needle mode only) |
| **GDL Resistance** | GDL baseline resistance (line plot) |
| **GDL Resistance @ X bar** | GDL resistance at the selected bar pressure (bar chart) |

All graphs are editable in the browser and exportable as SVG via the Plotly modebar.

## Typical workflow

1. Start the app — or load a saved **project** to continue where you left off — and (optionally) set **Bulk Resistance (Needle)** and **Thermal Correction**.
2. Import measurements — drag & drop into a group, or scan a folder.
3. Optionally create an **average** of repeat measurements.
4. Adjust trace styles in **Trace Options** if needed.
5. Click **Update Plot** to (re)generate all plots.
6. Optionally **Save project** to keep the data and all settings for later.