"""
ICR Plotter (in-memory uploads)

- Grouped uploads like Plotting/EDX.py
- Each group accepts:
  - GDL before (baseline)
  - GDL after (baseline)
  - Measurements (multiple)
- Computes GDL-corrected contact resistance (no needle correction)
- Line plot with editable styles per measurement

Dash pages integration for the web app.
"""

import base64
import io
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

import dash
from dash import dcc, html, Input, Output, State, ALL, no_update, ctx, callback, ClientsideFunction, clientside_callback
import pandas as pd
import plotly.graph_objs as go

# Standalone version of the ICR/TPR analysis page:
# no login required, backend constants inlined below.


def is_authenticated():
    """Standalone app: always authenticated (no login required)."""
    return True


DASH_OPTIONS = [
    {"label": "solid", "value": "solid"},
    {"label": "dash", "value": "dash"},
    {"label": "dot", "value": "dot"},
    {"label": "dashdot", "value": "dashdot"},
    {"label": "longdash", "value": "longdash"},
    {"label": "longdashdot", "value": "longdashdot"},
]

GROUP_COLORS = [
    "whitesmoke", "lightcyan", "linen", "lavender", "mistyrose",
    "honeydew", "thistle", "seashell", "aliceblue", "palegoldenrod",
    "beige", "palegreen", "wheat", "plum", "lightblue",
    "bisque", "gainsboro", "mintcream", "lemonchiffon", "lightgoldenrodyellow"
]

BAR_PATTERN_OPTIONS = [
    {"label": "none", "value": ""},
    {"label": "diagonal /", "value": "/"},
    {"label": "diagonal \\", "value": "\\"},
    {"label": "cross x", "value": "x"},
    {"label": "cross +", "value": "+"},
    {"label": "horizontal -", "value": "-"},
    {"label": "vertical |", "value": "|"},
    {"label": "dots .", "value": "."},
]


REQUIRED_COLUMNS = {
    "I_act/ mA",
    "p_sample_act / bar",
    "measuring area / cm2",
}
DEFAULT_MEASUREMENT_AREA_CM2 = 4.15
OPACITY_OPTIONS = [
    {"label": f"{percent}%", "value": percent / 100}
    for percent in (100, 75, 50, 25)
]


def nearest_opacity(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 1.0
    return min((option["value"] for option in OPACITY_OPTIONS), key=lambda option: abs(option - value))


def get_voltage_columns(thermo_correction: bool, use_needle: bool = False):
    total_col = "U_total_th / mV" if thermo_correction else "U_total raw/ mV"
    needle_col = None
    if use_needle:
        needle_col = "U_needle_th / mV" if thermo_correction else "U_needle raw/ mV"
    return total_col, needle_col


def assign_measurement_cycles(pressures: pd.Series) -> pd.Series:
    """Assign sweep numbers while preserving the order in the measurement file."""
    cycles = []
    cycle_number = 1
    seen_pressures = set()
    previous_pressure = None

    for pressure in pressures.tolist():
        if previous_pressure is None:
            seen_pressures.add(pressure)
        elif pressure != previous_pressure:
            if pressure in seen_pressures:
                cycle_number += 1
                seen_pressures = set()
            seen_pressures.add(pressure)
        cycles.append(cycle_number)
        previous_pressure = pressure

    return pd.Series(cycles, index=pressures.index, dtype="int64")


def decode_dcc_upload(contents: str) -> bytes:
    _, b64 = contents.split(",", 1)
    return base64.b64decode(b64)


def sanitize_token(s: str) -> str:
    s = ("" if s is None else str(s)).strip()
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"[^A-Za-z0-9_\-]+", "", s)
    return s[:96]


def sanitize_group_name(name: str) -> str:
    return sanitize_token(name)[:64]


def unique_filename(existing: dict, filename: str) -> str:
    if filename not in existing:
        return filename
    stem, dot, suffix = filename.partition(".")
    k = 1
    while True:
        candidate = f"{stem}_{k}.{suffix}" if dot else f"{filename}_{k}"
        if candidate not in existing:
            return candidate
        k += 1


def series_key(group: str, filename: str) -> str:
    return f"{group}||{filename}"


def unique_preserve_order(seq):
    seen = set()
    out = []
    for item in seq:
        if item not in seen:
            out.append(item)
            seen.add(item)
    return out


COLOR_NAME_MAP = {
    "#1f77b4": "blue",
    "#ff7f0e": "orange",
    "#2ca02c": "green",
    "#d62728": "red",
    "#9467bd": "purple",
    "#8c564b": "brown",
    "#e377c2": "pink",
    "#7f7f7f": "gray",
    "#bcbd22": "olive",
    "#17becf": "cyan",
}

PLOTLY_BOLD_COLORS = [
    ("Bold purple", "rgb(127, 60, 141)"),
    ("Bold green", "rgb(17, 165, 121)"),
    ("Bold blue", "rgb(57, 105, 172)"),
    ("Bold yellow", "rgb(242, 183, 1)"),
    ("Bold pink", "rgb(231, 63, 116)"),
    ("Bold lime", "rgb(128, 186, 90)"),
    ("Bold orange", "rgb(230, 131, 16)"),
    ("Bold teal", "rgb(0, 134, 149)"),
    ("Bold magenta", "rgb(207, 28, 144)"),
    ("Bold salmon", "rgb(249, 123, 114)"),
    ("Bold gray", "rgb(165, 170, 153)"),
]


def build_color_options(colors) -> List[dict]:
    options = []
    used_labels = set()
    for color in unique_preserve_order(colors):
        if not color:
            continue
        normalized = str(color).lower()
        label = COLOR_NAME_MAP.get(normalized, str(color).replace("_", " ").title())
        if label in used_labels:
            label = f"{label} ({color})"
        used_labels.add(label)
        options.append({"label": label, "value": color})
    return options


COLOR_SCHEMES = {
    "default": build_color_options([
        "black", "blue", "green", "magenta", "cyan",
        "grey", "purple", "orange", "red", "brown",
    ]),
    "plotly_bold": [{"label": label, "value": value} for label, value in PLOTLY_BOLD_COLORS],
}
COLOR_OPTIONS = COLOR_SCHEMES["default"]


def bar_label_color(color: str) -> str:
    """Choose black or white bar text based on the bar fill luminance."""
    named = {
        "black": (0, 0, 0), "navy": (0, 0, 128), "darkgreen": (0, 100, 0),
        "darkred": (139, 0, 0), "purple": (128, 0, 128), "brown": (165, 42, 42),
        "blue": (0, 0, 255), "red": (255, 0, 0), "green": (0, 128, 0),
        "orange": (255, 165, 0), "yellow": (255, 255, 0), "white": (255, 255, 255),
    }
    value = str(color or "black").lower().strip()
    rgb = named.get(value)
    if value.startswith("rgb"):
        numbers = re.findall(r"\d+", value)
        if len(numbers) >= 3:
            rgb = tuple(int(n) for n in numbers[:3])
    elif value.startswith("#") and len(value) == 7:
        rgb = tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
    if rgb is None:
        return "white" if value in {"rebeccapurple", "indigo", "maroon", "teal"} else "black"
    luminance = (0.299 * rgb[0]) + (0.587 * rgb[1]) + (0.114 * rgb[2])
    return "white" if luminance < 145 else "black"


def swatch(color: str) -> html.Div:
    return html.Div(
        style={
            "width": "16px",
            "height": "16px",
            "border": "1px solid rgba(0, 0, 0, 0.35)",
            "backgroundColor": color or "transparent",
            "flex": "0 0 auto",
            "display": "inline-block",
            "verticalAlign": "middle",
            "borderRadius": "2px",
        }
    )


def read_tabular_bytes(raw: bytes) -> pd.DataFrame:
    return pd.read_csv(
        io.BytesIO(raw),
        encoding="cp1252",
        sep="\t",
        decimal=",",
    )


def scan_measurement_folder(folder):
    """Match each measurement to GDL files bracketing its recorded time range."""
    root = Path(folder).expanduser().resolve(strict=True)
    measurements_dir = root / "measurements"
    corrections_dir = root / "gdl-correction"
    if not measurements_dir.is_dir() or not corrections_dir.is_dir():
        raise ValueError("The folder must contain 'measurements' and 'gdl-correction' subfolders.")

    def time_range(path):
        frame = read_tabular_bytes(path.read_bytes())
        if not {"date", "time"}.issubset(frame.columns) or not REQUIRED_COLUMNS.issubset(frame.columns):
            raise ValueError("missing required columns")
        times = pd.to_datetime(frame["date"].astype(str) + " " + frame["time"].astype(str), dayfirst=True, errors="coerce")
        if times.isna().all():
            raise ValueError("no valid measurement timestamps")
        return times.min(), times.max()

    corrections = []
    warnings = []
    for path in sorted(corrections_dir.glob("*.txt")):
        try:
            start, end = time_range(path)
            corrections.append((start, end, path))
        except (OSError, ValueError, UnicodeError, pd.errors.ParserError) as exc:
            warnings.append(f"Skipped GDL file {path.name}: {exc}")
    matches = {}
    for path in sorted(measurements_dir.glob("*.txt")):
        try:
            start, end = time_range(path)
            before = [item for item in corrections if item[1] < start]
            after = [item for item in corrections if item[0] > end]
            if not before or not after:
                warnings.append(f"{path.name}: no GDL file strictly before and after the measurement.")
                continue
            previous = max(before, key=lambda item: item[1])
            following = min(after, key=lambda item: item[0])
            matches[path.name] = {"measurement": path, "before": previous[2], "after": following[2]}
        except (OSError, ValueError, UnicodeError, pd.errors.ParserError) as exc:
            warnings.append(f"Skipped measurement {path.name}: {exc}")
    return matches, warnings


# --------------------------------------------------------------------------
# Projects: the imported files plus all trace, GDL, plot and analysis settings,
# saved as one JSON file on this computer so a session can be reopened later.
# --------------------------------------------------------------------------
PROJECT_FORMAT = "icr-tpr-project"
PROJECT_VERSION = 1
PROJECT_SUFFIX = ".icrproject.json"

# dcc.Store ids that hold the session data.
PROJECT_STORES = [
    "icr_groups_store",
    "icr_uploads_store",
    "icr_average_groups",
    "icr_series_styles_store",
    "icr_series_order_store",
    "icr_separator_counter_store",
    "icr_gdl_options_store",
]

# Controls whose "value" is saved with a project.  Screen preferences (Laptop,
# Dark mode) are deliberately not part of a project.
PROJECT_SETTINGS = [
    # Analysis options
    "icr_calc_mode",
    "icr_thermo_correction",
    "icr_bar_pressure",
    "icr_measurement_area",
    "icr_area_specific",
    "icr_bulk_thickness_specific",
    "icr_bulk_thickness_mm",
    "icr_fixed_tpr_enabled",
    "icr_fixed_tpr",
    # Trace options
    "icr_color_scheme",
    # Plot options
    "icr_legend_preset",
    "icr_legend_x",
    "icr_legend_y",
    "icr_hide_legend",
    "icr_y_min",
    "icr_y_max",
    "icr_x_min",
    "icr_x_max",
    "icr_line_size_preset",
    "icr_line_width",
    "icr_line_height",
    "icr_bar_size_preset",
    "icr_bar_width",
    "icr_bar_height",
    "icr_bar_no_gap",
    "icr_show_bar_labels",
    "icr_hide_titles",
    "icr_hide_line_grid",
    "icr_show_average_points",
]

_PROJECT_FILE_RE = re.compile(r"^[A-Za-z0-9_\-]+" + re.escape(PROJECT_SUFFIX) + r"$")


def projects_dir() -> Path:
    """Folder for saved projects: $ICR_PROJECTS_DIR, else Documents/ICR-TPR Projects."""
    override = os.environ.get("ICR_PROJECTS_DIR")
    if override:
        return Path(override).expanduser()
    documents = Path.home() / "Documents"
    return (documents if documents.is_dir() else Path.home()) / "ICR-TPR Projects"


def project_file_name(name: str) -> str:
    token = sanitize_token(name)
    if not token:
        raise ValueError("Enter a project name (letters, digits, '-' or '_').")
    return token + PROJECT_SUFFIX


def project_path(file_name: str) -> Path:
    """Resolve a project file inside the projects folder; refuse anything else."""
    if not file_name or not _PROJECT_FILE_RE.match(str(file_name)):
        raise ValueError("Invalid project file name.")
    return projects_dir() / file_name


def list_projects() -> List[dict]:
    """Saved projects, newest first: [{'file', 'name', 'saved_at'}]."""
    folder = projects_dir()
    if not folder.is_dir():
        return []
    projects = []
    for path in folder.glob("*" + PROJECT_SUFFIX):
        if not _PROJECT_FILE_RE.match(path.name):
            continue
        name, saved_at = path.name[: -len(PROJECT_SUFFIX)], None
        try:
            with path.open("r", encoding="utf-8") as handle:
                header = json.load(handle)
            name = header.get("name") or name
            saved_at = header.get("saved_at")
        except (OSError, ValueError):
            pass
        projects.append({"file": path.name, "name": name, "saved_at": saved_at, "mtime": path.stat().st_mtime})
    projects.sort(key=lambda item: item["mtime"], reverse=True)
    return projects


def format_saved_at(saved_at) -> str:
    try:
        return datetime.fromisoformat(saved_at).strftime("%d.%m.%Y %H:%M") if saved_at else ""
    except (TypeError, ValueError):
        return ""


def project_option_label(project: dict) -> str:
    stamp = format_saved_at(project.get("saved_at"))
    return f"{project['name']}  ·  {stamp}" if stamp else project["name"]


def write_project(name: str, stores: Dict, settings: Dict) -> Tuple[str, bool]:
    """Write a project file atomically. Returns (file name, existed before)."""
    file_name = project_file_name(name)
    path = project_path(file_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    payload = {
        "format": PROJECT_FORMAT,
        "version": PROJECT_VERSION,
        "name": str(name).strip(),
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "settings": settings,
        "stores": stores,
    }
    tmp_path = path.with_name(path.name + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    os.replace(tmp_path, path)
    return file_name, existed


def read_project(file_name: str) -> Dict:
    path = project_path(file_name)
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict) or payload.get("format") != PROJECT_FORMAT:
        raise ValueError(f"'{file_name}' is not an ICR/TPR project file.")
    if int(payload.get("version") or 0) > PROJECT_VERSION:
        raise ValueError("This project was saved by a newer version of the app.")
    return payload


def compute_gdl_avg(
    df_gdl1: pd.DataFrame,
    df_gdl2: pd.DataFrame,
    use_needle: bool,
    thermo_correction: bool = True,
) -> pd.DataFrame:
    total_col, _ = get_voltage_columns(thermo_correction)
    for df in (df_gdl1, df_gdl2):
        missing = (REQUIRED_COLUMNS | {total_col}) - set(df.columns)
        if missing:
            raise ValueError(f"GDL file missing columns: {', '.join(sorted(missing))}")

        df["R_ges"] = df[total_col] / df["I_act/ mA"]
        df["p_rounded"] = df["p_sample_act / bar"].round()
        if not use_needle:
            df["i_rounded"] = df["I_act/ mA"].round()

    df_gdl = pd.concat([df_gdl1, df_gdl2], ignore_index=True)
    if use_needle:
        df_gdl_avg = df_gdl.groupby(["p_rounded"], as_index=False)["R_ges"].mean()
    else:
        df_gdl_avg = df_gdl.groupby(["p_rounded", "i_rounded"], as_index=False)["R_ges"].mean()
    return df_gdl_avg.rename(columns={"R_ges": "R_ges_avg"})


def compute_measurement_summary(
    df_data: pd.DataFrame,
    gdl_avg: pd.DataFrame,
    use_needle: bool,
    measurement_area: float = DEFAULT_MEASUREMENT_AREA_CM2,
    area_specific: bool = True,
    bulk_thickness_specific: bool = False,
    bulk_thickness_mm: float = None,
    thermo_correction: bool = True,
    selected_cycles=None,
    selected_currents=None,
    fixed_tpr: float = 0.0,
    fixed_tpr_enabled: bool = True,
) -> pd.DataFrame:
    total_col, needle_col = get_voltage_columns(thermo_correction, use_needle)
    required_columns = REQUIRED_COLUMNS | {total_col}
    if needle_col:
        required_columns.add(needle_col)
    missing = required_columns - set(df_data.columns)
    if missing:
        raise ValueError(f"Measurement file missing columns: {', '.join(sorted(missing))}")

    df_data = df_data.copy()
    df_data["p_rounded"] = df_data["p_sample_act / bar"].round()
    df_data["cycle"] = assign_measurement_cycles(df_data["p_rounded"])
    df_data["current_rounded_mA"] = df_data["I_act/ mA"].round(-3)
    available_cycles = sorted(df_data["cycle"].dropna().astype(int).unique().tolist())
    available_currents = sorted(df_data["current_rounded_mA"].dropna().astype(int).unique().tolist())
    if selected_cycles is not None:
        df_data = df_data[df_data["cycle"].isin(selected_cycles)]
    if selected_currents is not None:
        df_data = df_data[df_data["current_rounded_mA"].isin(selected_currents)]
    if use_needle:
        df_data = df_data.merge(gdl_avg, on=["p_rounded"], how="left")
        if fixed_tpr_enabled:
            # Fixed bulk resistance replaces the measured needle for the ICR correction:
            # no needle voltage is subtracted here, the fixed value is applied
            # below as a ÷2 correction (same effect as the measured needle).
            df_data["U_diff"] = df_data[total_col]
        else:
            df_data["U_diff"] = df_data[total_col] - df_data[needle_col]
        df_data["Rges"] = (df_data["U_diff"] / df_data["I_act/ mA"]) - df_data["R_ges_avg"]
    else:
        df_data["i_rounded"] = df_data["I_act/ mA"].round()
        df_data = df_data.merge(gdl_avg, on=["p_rounded", "i_rounded"], how="left")
        df_data["Rges"] = (df_data[total_col] / df_data["I_act/ mA"]) - df_data["R_ges_avg"]
    # Use the Analysis Options area consistently for every calculated
    # resistance; the area recorded in an individual file is informational.
    resistance_scale = measurement_area * 1000 if area_specific else 1000
    bulk_resistance_scale = resistance_scale
    if bulk_thickness_specific and bulk_thickness_mm and bulk_thickness_mm > 0:
        bulk_resistance_scale = 1000 / bulk_thickness_mm
    df_data["R_contact [mOhm*cm2]"] = df_data["Rges"] / 2 * resistance_scale
    if fixed_tpr_enabled and fixed_tpr:
        # Fixed bulk-resistance correction: same effect as the measured needle
        # (R_needle is subtracted from the stack resistance, so ICR drops by R_bulk/2).
        df_data["R_contact [mOhm*cm2]"] = df_data["R_contact [mOhm*cm2]"] - fixed_tpr / 2
    # Total measured resistance is the directly measured stack resistance.  It
    # must never be adjusted for fixed or measured bulk resistance.
    df_data["R_total [mOhm*cm2]"] = df_data[total_col] / df_data["I_act/ mA"] * resistance_scale
    # TPR (through-plane resistance) = Total Resistance - GDL correction, i.e.
    # the GDL average resistance subtracted point by point in the same units.
    df_data["R_tpr [mOhm*cm2]"] = df_data["R_total [mOhm*cm2]"] - df_data["R_ges_avg"] * resistance_scale
    df_data["current_rounded_mA"] = df_data["I_act/ mA"].round(-3)
    if use_needle:
        df_data["R_needle [mOhm*cm2]"] = (
            df_data[needle_col] / df_data["I_act/ mA"] * bulk_resistance_scale
        )

    aggregations = {
        "mean": ("R_contact [mOhm*cm2]", "mean"),
        "std": ("R_contact [mOhm*cm2]", "std"),
        "total_mean": ("R_total [mOhm*cm2]", "mean"),
        "total_std": ("R_total [mOhm*cm2]", "std"),
        "tp_mean": ("R_tpr [mOhm*cm2]", "mean"),
        "tp_std": ("R_tpr [mOhm*cm2]", "std"),
    }
    if use_needle:
        aggregations.update({
            "needle_mean": ("R_needle [mOhm*cm2]", "mean"),
            "needle_std": ("R_needle [mOhm*cm2]", "std"),
        })
    df_grouped = df_data.groupby("p_rounded").agg(**aggregations).reset_index()
    df_grouped.attrs["available_cycles"] = available_cycles
    df_grouped.attrs["available_currents"] = available_currents
    cycle_aggregations = {
        "icr_mean": ("R_contact [mOhm*cm2]", "mean"),
    }
    if use_needle:
        cycle_aggregations["tpr_mean"] = ("R_needle [mOhm*cm2]", "mean")
    df_grouped.attrs["cycle_summary"] = (
        df_data.groupby(["cycle", "p_rounded"])
        .agg(**cycle_aggregations)
        .reset_index()
    )
    current_density_aggregations = {
        "icr_mean": ("R_contact [mOhm*cm2]", "mean"),
    }
    if use_needle:
        current_density_aggregations["tpr_mean"] = ("R_needle [mOhm*cm2]", "mean")
    df_grouped.attrs["current_density_summary"] = (
        df_data.groupby(["cycle", "current_rounded_mA", "p_rounded"])
        .agg(**current_density_aggregations)
        .reset_index()
    )
    if use_needle:
        df_grouped["needle_overall_mean"] = df_data["R_needle [mOhm*cm2]"].mean()
        df_grouped["needle_overall_std"] = df_data["R_needle [mOhm*cm2]"].std()
    return df_grouped


def compute_gdl_plot_summary(
    df: pd.DataFrame,
    measurement_area: float,
    thermo_correction: bool = True,
    area_specific: bool = True,
) -> pd.DataFrame:
    """Return GDL resistance in the selected resistance units, grouped by pressure."""
    df = df.copy()
    total_col, _ = get_voltage_columns(thermo_correction)
    df["p_rounded"] = df["p_sample_act / bar"].round()
    resistance_scale = measurement_area * 1000 if area_specific else 1000
    df["R_gdl [mOhm*cm2]"] = df[total_col] / df["I_act/ mA"] * resistance_scale
    return (
        df.groupby("p_rounded")
        .agg(mean=("R_gdl [mOhm*cm2]", "mean"), std=("R_gdl [mOhm*cm2]", "std"))
        .reset_index()
    )


def compute_contact_area(df_data: pd.DataFrame):
    """Mean contact area derived from the recorded actual-pressure ratio."""
    required = {"p_act / bar", "p_sample_act / bar"}
    if not required.issubset(df_data.columns):
        return None
    actual_pressure = pd.to_numeric(df_data["p_act / bar"], errors="coerce")
    sample_pressure = pd.to_numeric(df_data["p_sample_act / bar"], errors="coerce")
    ratios = actual_pressure / sample_pressure.where(sample_pressure != 0)
    contact_areas = (4.15 * ratios / 0.2113).replace([float("inf"), float("-inf")], pd.NA).dropna()
    if contact_areas.empty:
        return None
    return round(float(contact_areas.mean()), 3)


def normalize_upload_list(contents, filenames) -> List[Tuple[str, str]]:
    if contents is None:
        return []
    if isinstance(contents, list):
        return list(zip(contents, filenames or []))
    return [(contents, filenames)]


def build_group_cards(groups: List[str], uploads_store: Dict):
    uploads_store = uploads_store or {}
    groups_sorted = sorted(groups or [])

    group_color_map = {g: GROUP_COLORS[i % len(GROUP_COLORS)] for i, g in enumerate(groups_sorted)}
    cards = []

    for group in groups_sorted:
        group_data = uploads_store.get(group, {}) or {}
        gdl_before = group_data.get("gdl_before") or {}
        gdl_after = group_data.get("gdl_after") or {}
        measurements = group_data.get("measurements", {}) or {}
        measurement_names = sorted(measurements.keys())

        background = group_color_map[group]
        rows = []
        for name in measurement_names:
            rows.append(
                html.Div(
                    [
                        dcc.Checklist(
                            id={"type": "icr_file_selector", "group": group, "file": name},
                            options=[{"label": name, "value": name}],
                            value=[name],
                            inputStyle={"marginRight": "6px", "marginLeft": "6px"},
                            style={"display": "inline-block"},
                            persistence=True,
                            persistence_type="memory",
                        ),
                    ],
                    style={"display": "flex", "alignItems": "center", "marginBottom": "4px"},
                )
            )

        cards.append(
            html.Div(
                [
                    html.H5(group, style={"marginTop": 0}),
                    html.Div(
                        [
                            html.Div("GDL before", style={"fontWeight": "bold"}),
                            dcc.Upload(
                                id={"type": "icr_group_upload", "group": group, "slot": "gdl_before"},
                                children=html.Div(["Drag & Drop .txt or ", html.A("Select File")]),
                                multiple=False,
                                style={
                                    "width": "100%",
                                    "height": "48px",
                                    "lineHeight": "48px",
                                    "borderWidth": "1px",
                                    "borderStyle": "dashed",
                                    "borderRadius": "6px",
                                    "textAlign": "center",
                                    "marginBottom": "6px",
                                },
                            ),
                            html.Div(
                gdl_before.get("filename", "(no file)"),
                                style={"fontSize": "12px", "color": "#444", "marginBottom": "8px"},
                            ),
                        ]
                    ),
                    html.Div(
                        [
                            html.Div("GDL after", style={"fontWeight": "bold"}),
                            dcc.Upload(
                                id={"type": "icr_group_upload", "group": group, "slot": "gdl_after"},
                                children=html.Div(["Drag & Drop .txt or ", html.A("Select File")]),
                                multiple=False,
                                style={
                                    "width": "100%",
                                    "height": "48px",
                                    "lineHeight": "48px",
                                    "borderWidth": "1px",
                                    "borderStyle": "dashed",
                                    "borderRadius": "6px",
                                    "textAlign": "center",
                                    "marginBottom": "6px",
                                },
                            ),
                            html.Div(
                gdl_after.get("filename", "(no file)"),
                                style={"fontSize": "12px", "color": "#444", "marginBottom": "8px"},
                            ),
                        ]
                    ),
                    html.Div(
                        [
                            html.Div("Measurements", style={"fontWeight": "bold"}),
                            dcc.Upload(
                                id={"type": "icr_group_upload", "group": group, "slot": "measurements"},
                                children=html.Div(["Drag & Drop .txt or ", html.A("Select Files")]),
                                multiple=True,
                                style={
                                    "width": "100%",
                                    "height": "50px",
                                    "lineHeight": "50px",
                                    "borderWidth": "1px",
                                    "borderStyle": "dashed",
                                    "borderRadius": "6px",
                                    "textAlign": "center",
                                    "marginBottom": "6px",
                                },
                            ),
                            html.Div(
                                rows or html.Div("(no measurements)", style={"fontSize": "12px", "color": "#444"}),
                                style={"maxHeight": "200px", "overflowY": "auto"},
                            ),
                        ]
                    ),
                ],
                className="icr-group-card",
                style={
                    "width": "24%",
                    "minWidth": "320px",
                    "display": "inline-block",
                    "verticalAlign": "top",
                    "padding": "10px",
                    "backgroundColor": background,
                    "boxSizing": "border-box",
                    "marginBottom": "10px",
                    "marginRight": "10px",
                    "borderRadius": "8px",
                },
            )
        )

    return cards, group_color_map


def selected_series_map(values_list, ids_list) -> Dict[str, bool]:
    selected = {}
    for values, id_ in zip(values_list or [], ids_list or []):
        if not id_:
            continue
        group = id_.get("group")
        filename = id_.get("file")
        if not group or not filename:
            continue
        key = series_key(group, filename)
        selected[key] = filename in (values or [])
    return selected


def collect_measurements(
    uploads_store: Dict,
    selected: Dict[str, bool],
    use_needle: bool,
    measurement_area: float = DEFAULT_MEASUREMENT_AREA_CM2,
    area_specific: bool = True,
    bulk_thickness_specific: bool = False,
    bulk_thickness_mm: float = None,
    thermo_correction: bool = True,
    series_styles=None,
    fixed_tpr: float = 0.0,
    fixed_tpr_enabled: bool = True,
) -> Tuple[Dict[str, dict], Dict[str, dict], List[str]]:
    uploads_store = uploads_store or {}
    series_data: Dict[str, dict] = {}
    gdl_data: Dict[str, dict] = {}
    errors: List[str] = []

    for group, group_data in uploads_store.items():
        gdl_before = group_data.get("gdl_before") or {}
        gdl_after = group_data.get("gdl_after") or {}
        measurements = group_data.get("measurements", {}) or {}

        if not gdl_before or not gdl_after:
            if measurements:
                errors.append(f"Group '{group}' has incomplete GDL files.")
            continue

        try:
            df_gdl1 = read_tabular_bytes(decode_dcc_upload(gdl_before["contents"]))
            df_gdl2 = read_tabular_bytes(decode_dcc_upload(gdl_after["contents"]))
            gdl_before_summary = compute_gdl_plot_summary(
                df_gdl1, measurement_area, thermo_correction, area_specific
            )
            gdl_after_summary = compute_gdl_plot_summary(
                df_gdl2, measurement_area, thermo_correction, area_specific
            )
            gdl_avg = compute_gdl_avg(
                df_gdl1,
                df_gdl2,
                use_needle=use_needle,
                thermo_correction=thermo_correction,
            )
            gdl_data[group] = {
                "before_pressure": gdl_before_summary["p_rounded"].tolist(),
                "before_mean": gdl_before_summary["mean"].tolist(),
                "before_std": gdl_before_summary["std"].tolist(),
                "after_pressure": gdl_after_summary["p_rounded"].tolist(),
                "after_mean": gdl_after_summary["mean"].tolist(),
                "after_std": gdl_after_summary["std"].tolist(),
            }
        except Exception as exc:
            errors.append(f"Group '{group}': GDL error ({exc})")
            continue

        for filename, meta in measurements.items():
            key = series_key(group, filename)
            if selected and not selected.get(key, False):
                continue
            try:
                df_data = read_tabular_bytes(decode_dcc_upload(meta["contents"]))
                contact_area = compute_contact_area(df_data)
                summary = compute_measurement_summary(
                    df_data,
                    gdl_avg,
                    use_needle=use_needle,
                    measurement_area=measurement_area,
                    area_specific=area_specific,
                    bulk_thickness_specific=bulk_thickness_specific,
                    bulk_thickness_mm=bulk_thickness_mm,
                    thermo_correction=thermo_correction,
                    selected_cycles=(series_styles or {}).get(key, {}).get("selected_cycles"),
                    selected_currents=(series_styles or {}).get(key, {}).get("selected_currents"),
                    fixed_tpr=fixed_tpr,
                    fixed_tpr_enabled=fixed_tpr_enabled,
                )
                cycle_summary = summary.attrs.get("cycle_summary", pd.DataFrame())
                current_density_summary = summary.attrs.get("current_density_summary", pd.DataFrame())
                cycle_data = []
                current_density_data = []
                if not cycle_summary.empty:
                    for cycle_number, cycle_frame in cycle_summary.groupby("cycle"):
                        cycle_record = {
                            "cycle": int(cycle_number),
                            "pressure": cycle_frame["p_rounded"].tolist(),
                            "icr_mean": cycle_frame["icr_mean"].tolist(),
                        }
                        if "tpr_mean" in cycle_frame:
                            cycle_record["tpr_mean"] = cycle_frame["tpr_mean"].tolist()
                        cycle_data.append(cycle_record)
                if not current_density_summary.empty:
                    for (cycle_number, current), density_frame in current_density_summary.groupby(["cycle", "current_rounded_mA"]):
                        density_record = {
                            "cycle": int(cycle_number),
                            "current": int(current),
                            "pressure": density_frame["p_rounded"].tolist(),
                            "icr_mean": density_frame["icr_mean"].tolist(),
                        }
                        if "tpr_mean" in density_frame:
                            density_record["tpr_mean"] = density_frame["tpr_mean"].tolist()
                        current_density_data.append(density_record)
                series_data[key] = {
                    "group": group,
                    "filename": filename,
                    "measurement_area_cm2": measurement_area,
                    "contact_area_cm2": contact_area,
                    "available_cycles": summary.attrs["available_cycles"],
                    "available_currents": summary.attrs["available_currents"],
                    "p_rounded": summary["p_rounded"].tolist(),
                    "mean": summary["mean"].tolist(),
                    "std": summary["std"].tolist(),
                    "total_mean": summary["total_mean"].tolist(),
                    "total_std": summary["total_std"].tolist(),
                    "tp_mean": summary["tp_mean"].tolist(),
                    "tp_std": summary["tp_std"].tolist(),
                    "needle_mean": summary.get("needle_mean", pd.Series(dtype=float)).tolist(),
                    "needle_std": summary.get("needle_std", pd.Series(dtype=float)).tolist(),
                    "needle_overall_mean": summary.get("needle_overall_mean", pd.Series(dtype=float)).iloc[0]
                    if "needle_overall_mean" in summary and not summary.empty else None,
                    "needle_overall_std": summary.get("needle_overall_std", pd.Series(dtype=float)).iloc[0]
                    if "needle_overall_std" in summary and not summary.empty else None,
                    "cycles": cycle_data,
                    "current_density": current_density_data,
                }
            except Exception as exc:
                errors.append(f"{group}/{filename}: {exc}")

    return series_data, gdl_data, errors


def average_measurements(name, members):
    """Average each measurement equally at each pressure; error is between-measurement SD."""
    rows = []
    for data in members:
        totals = data.get("total_mean") or []
        through_plane = data.get("tp_mean") or []
        for index, pressure in enumerate(data["p_rounded"]):
            rows.append({"pressure": pressure, "icr": data["mean"][index],
                         "total": totals[index] if index < len(totals) else None,
                         "tp": through_plane[index] if index < len(through_plane) else None,
                         "tpr": data["needle_mean"][index] if index < len(data["needle_mean"]) else None})
    frame = pd.DataFrame(rows, columns=["pressure", "icr", "total", "tp", "tpr"])
    frame["tpr"] = pd.to_numeric(frame["tpr"], errors="coerce")
    frame["total"] = pd.to_numeric(frame["total"], errors="coerce")
    frame["tp"] = pd.to_numeric(frame["tp"], errors="coerce")
    grouped = frame.groupby("pressure").agg(
        icr=("icr", "mean"), std=("icr", "std"),
        total=("total", "mean"), total_std=("total", "std"),
        tp=("tp", "mean"), tp_std=("tp", "std"),
        tpr=("tpr", "mean"), tpr_std=("tpr", "std"),
    ).reset_index()
    result = {
        "group": "Averages", "filename": name,
        "measurement_area_cm2": (
            float(pd.Series([m.get("measurement_area_cm2") for m in members], dtype=float).mean())
            if any(m.get("measurement_area_cm2") is not None for m in members) else None
        ),
        "contact_area_cm2": (
            round(float(pd.Series([m.get("contact_area_cm2") for m in members], dtype=float).mean()), 3)
            if any(m.get("contact_area_cm2") is not None for m in members) else None
        ),
        "available_cycles": sorted({v for d in members for v in d["available_cycles"]}),
        "available_currents": sorted({v for d in members for v in d["available_currents"]}),
        "p_rounded": grouped["pressure"].tolist(), "mean": grouped["icr"].tolist(),
        "std": grouped["std"].tolist(), "needle_mean": grouped["tpr"].tolist(),
        "needle_std": grouped["tpr_std"].tolist(), "cycles": [], "current_density": [],
        "total_mean": grouped["total"].tolist(),
        "total_std": grouped["total_std"].tolist(),
        "tp_mean": grouped["tp"].tolist(),
        "tp_std": grouped["tp_std"].tolist(),
        "average_members": members,
    }
    overall = pd.Series([d.get("needle_overall_mean") for d in members], dtype=float).dropna()
    result["needle_overall_mean"] = float(overall.mean()) if not overall.empty else None
    result["needle_overall_std"] = float(overall.std()) if not overall.empty else None
    for source, keys in (("cycles", ["cycle"]), ("current_density", ["cycle", "current"])):
        points = []
        for data in members:
            for entry in data[source]:
                for idx, pressure in enumerate(entry["pressure"]):
                    point = {k: entry[k] for k in keys}
                    point.update(pressure=pressure, icr_mean=entry["icr_mean"][idx],
                                 tpr_mean=entry["tpr_mean"][idx] if "tpr_mean" in entry else None)
                    points.append(point)
        if not points:
            continue
        points_df = pd.DataFrame(points)
        points_df["tpr_mean"] = pd.to_numeric(points_df["tpr_mean"], errors="coerce")
        grouped_points = points_df.groupby(keys + ["pressure"], as_index=False)[["icr_mean", "tpr_mean"]].mean()
        for group_key, group_frame in grouped_points.groupby(keys[0] if len(keys) == 1 else keys):
            key_values = (group_key,) if len(keys) == 1 else group_key
            entry = dict(zip(keys, key_values))
            entry.update(pressure=group_frame["pressure"].tolist(), icr_mean=group_frame["icr_mean"].tolist())
            if group_frame["tpr_mean"].notna().any():
                entry["tpr_mean"] = group_frame["tpr_mean"].tolist()
            result[source].append(entry)
    return result


GRAPH_CONFIG = {
    "displaylogo": False,
    "editable": True,
    "displayModeBar": "hover",
    "toImageButtonOptions": {"format": "svg"},
}

PLOT_DOWNLOAD_FILENAMES = {
    "icr_plot": "icr_line_plot",
    "icr_bar_plot": "icr_bar_plot",
    "icr_total_line_plot": "total_line_plot",
    "icr_total_bar_plot": "total_bar_plot",
    "icr_tpr_line_plot": "tpr_line_plot",
    "icr_tpr_bar_plot": "tpr_bar_plot",
    "icr_needle_line_plot": "bulk_resistance_line_plot",
    "icr_needle_bar_plot": "bulk_resistance_bar_plot",
    "icr_gdl_line_plot": "gdl_line_plot",
    "icr_gdl_bar_plot": "gdl_bar_plot",
    "icr_measurement_components_plot": "measurement_components_plot",
    "icr_measurement_components_bar_plot": "measurement_components_bar_plot",
    "icr_cycle_icr_plot": "icr_cycle_plot",
    "icr_current_density_plot": "icr_current_plot",
    "icr_cycle_tpr_plot": "tpr_cycle_plot",
    "icr_tpr_current_plot": "tpr_current_plot",
}

# The six main result charts bundled by the Download all plots action.
MAIN_PLOT_EXPORTS = [
    ("icr_plot", "icr_line_plot"),
    ("icr_bar_plot", "icr_bar_plot"),
    ("icr_total_line_plot", "total_line_plot"),
    ("icr_total_bar_plot", "total_bar_plot"),
    ("icr_tpr_line_plot", "tpr_line_plot"),
    ("icr_tpr_bar_plot", "tpr_bar_plot"),
]

PLOT_DATA_EXPORTS = [
    ("icr_plot", "ICR line plot"),
    ("icr_bar_plot", "ICR bar plot"),
    ("icr_total_line_plot", "Total resistance line plot"),
    ("icr_total_bar_plot", "Total resistance bar plot"),
    ("icr_tpr_line_plot", "TPR line plot"),
    ("icr_tpr_bar_plot", "TPR bar plot"),
    ("icr_needle_line_plot", "Bulk resistance line plot"),
    ("icr_needle_bar_plot", "Bulk resistance bar plot"),
    ("icr_gdl_line_plot", "GDL line plot"),
    ("icr_gdl_bar_plot", "GDL bar plot"),
    ("icr_measurement_components_plot", "Measurement components plot"),
    ("icr_measurement_components_bar_plot", "Measurement components bar plot"),
    ("icr_cycle_icr_plot", "ICR cycle plot"),
    ("icr_current_density_plot", "ICR current plot"),
    ("icr_cycle_tpr_plot", "TPR cycle plot"),
    ("icr_tpr_current_plot", "TPR current plot"),
]


def field(label, *children, grow=False, **kwargs):
    """A labelled form field: label on top, control(s) below."""
    class_name = "icr-field icr-field-grow" if grow else "icr-field"
    content = ([html.Label(label)] if label is not None else []) + list(children)
    return html.Div(content, className=class_name, **kwargs)


def inline(*children, **kwargs):
    """Controls side by side, vertically centred."""
    return html.Div(list(children), className="icr-inline", **kwargs)


def option_group(title, *children):
    """A titled block of related options (used in Plot Options)."""
    return html.Div([html.Div(title, className="icr-section-title"), *children], className="icr-option-group")


def plot_card(header, graph_id, header_id=None, controls=None, card_id=None, style=None):
    """A chart on a white card with its title (and optional selectors) above it."""
    header_kwargs = {"id": header_id} if header_id else {}
    graph_config = dict(GRAPH_CONFIG)
    graph_config["toImageButtonOptions"] = {
        **GRAPH_CONFIG["toImageButtonOptions"],
        "filename": PLOT_DOWNLOAD_FILENAMES.get(graph_id, graph_id),
    }
    children = []
    if controls:
        children.append(html.Div(controls, className="icr-plot-controls"))
    children.append(html.Div(header, className="icr-plot-header", **header_kwargs))
    children.append(dcc.Graph(id=graph_id, config=graph_config))
    card_kwargs = {"id": card_id} if card_id else {}
    if style is not None:
        card_kwargs["style"] = style
    return html.Div(children, className="icr-plot-card", **card_kwargs)


def layout():
    if not is_authenticated():
        return html.Div(["Please ", dcc.Link("login", href="/login"), " to access the app."])

    return html.Div(
        [
            # ---------------------------------------------------------- header
            html.Div(
                [
                    html.Div(
                        [
                            html.Div("ZBT", className="icr-brand-mark"),
                            html.Div(
                                [
                                    html.Div("Test & Analysis", className="icr-brand-kicker"),
                                    html.H3("ICR / TPR Analysis"),
                                    html.Div("Import data, configure the evaluation and compare results.", className="icr-page-subtitle"),
                                ]
                            ),
                        ],
                        className="icr-brand",
                    ),
                    html.Div(
                        [
                            html.Div(
                                dcc.Checklist(
                                    id="icr_laptop_mode",
                                    options=[{"label": "Laptop", "value": "laptop"}],
                                    value=[],
                                    persistence=True,
                                    persistence_type="local",
                                    className="icr-darkmode-toggle",
                                ),
                                title="Compact layout and plot sizes for 13-inch screens (default: 24-inch)",
                            ),
                            dcc.Checklist(
                                id="icr_dark_mode",
                                options=[{"label": "Dark mode", "value": "dark"}],
                                value=[],
                                persistence=True,
                                persistence_type="local",
                                className="icr-darkmode-toggle",
                            ),
                        ],
                        className="icr-header-toggles",
                    ),
                ],
                className="icr-page-header",
            ),
            # -------------------------------------------------------- projects
            html.Div(
                [
                    html.Div("Projects", className="icr-panel-title"),
                    html.Div(
                        [
                            # Left: save the current session
                            html.Div(
                                [
                                    html.Div("Save current setup", className="icr-section-title"),
                                    html.Div(
                                        "Stores the imported files, averages, trace and GDL options, plot and analysis options.",
                                        className="icr-hint",
                                    ),
                                    html.Div(
                                        [
                                            field(
                                                "Project name",
                                                dcc.Input(
                                                    id="icr_project_name",
                                                    type="text",
                                                    placeholder="e.g. coating_study_2024",
                                                    debounce=False,
                                                    style={"width": "100%"},
                                                ),
                                                grow=True,
                                            ),
                                            html.Button("Save project", id="icr_project_save", n_clicks=0, className="icr-btn-primary"),
                                        ],
                                        className="icr-row",
                                    ),
                                ],
                                className="icr-split-col",
                            ),
                            html.Div(className="icr-panel-divider"),
                            # Right: open or delete a saved project
                            html.Div(
                                [
                                    html.Div("Open saved project", className="icr-section-title"),
                                    html.Div(
                                        ["Saved on this computer in ", html.Code(id="icr_projects_folder")],
                                        className="icr-hint",
                                    ),
                                    html.Div(
                                        [
                                            field(
                                                "Saved projects",
                                                dcc.Dropdown(
                                                    id="icr_project_select",
                                                    options=[],
                                                    value=None,
                                                    placeholder="Select a project",
                                                    clearable=False,
                                                ),
                                                grow=True,
                                            ),
                                            html.Button("Load project", id="icr_project_load", n_clicks=0, className="icr-btn-primary"),
                                            html.Button("Delete", id="icr_project_delete", n_clicks=0, className="icr-btn-danger"),
                                        ],
                                        className="icr-row",
                                    ),
                                ],
                                className="icr-split-col",
                            ),
                        ],
                        className="icr-split",
                    ),
                    html.Div(id="icr_project_message", style={"marginTop": "10px"}),
                    dcc.ConfirmDialog(id="icr_project_delete_confirm"),
                    dcc.Store(id="icr_projects_refresh", storage_type="memory", data=0),
                    # Saved values handed to the preset / default callbacks that a load triggers.
                    dcc.Store(id="icr_project_pending", storage_type="memory", data=None),
                ],
                className="icr-analysis-panel icr-panel-projects",
            ),
            # ---------------------------------------------------------- import
            html.Div(
                [
                    html.Div("Import", className="icr-panel-title"),
                    html.Div(
                        [
                            # Left: manual groups and drag-and-drop uploads
                            html.Div(
                                [
                                    html.Div("Drag and Drop Import (Manual)", className="icr-section-title"),
                                    html.Div(
                                        "Create a group, then drop the GDL files and measurements into its card.",
                                        className="icr-hint",
                                    ),
                                    html.Div(
                                        [
                                            field(
                                                "Create group",
                                                dcc.Input(
                                                    id="icr_new_group_name",
                                                    type="text",
                                                    placeholder="e.g. sample_set_01",
                                                    style={"width": "100%"},
                                                ),
                                                grow=True,
                                            ),
                                            html.Button("Add group", id="icr_add_group_btn", n_clicks=0, className="icr-btn-primary"),
                                            html.Button("Clear all", id="icr_clear_all_btn", n_clicks=0),
                                        ],
                                        className="icr-row",
                                    ),
                                    html.Div(id="icr_action_msg", style={"marginTop": "8px"}),
                                    html.Div(
                                        [
                                            html.Button(
                                                "Show imported measurements",
                                                id="icr_import_feedback_toggle",
                                                n_clicks=0,
                                                title="Expand to review the imported groups and text filenames",
                                                className="icr-btn-ghost",
                                            ),
                                            html.Div(id="icr_import_summary", className="icr-hint", style={"margin": 0}),
                                        ],
                                        className="icr-inline",
                                        style={"marginTop": "12px", "flexWrap": "wrap"},
                                    ),
                                    html.Div(
                                        id="icr_import_feedback_container",
                                        style={"display": "none", "marginTop": "12px"},
                                        children=[html.Div(id="icr_group_cards_container")],
                                    ),
                                ],
                                className="icr-split-col",
                            ),
                            html.Div(className="icr-panel-divider"),
                            # Right: folder import
                            html.Div(
                                [
                                    html.Div("Folder Import (Auto)", className="icr-section-title"),
                                    html.Div(
                                        "Enter a folder path accessible to the application server, containing "
                                        "measurements and gdl-correction subfolders.",
                                        className="icr-hint",
                                    ),
                                    html.Div(
                                        [
                                            field(
                                                "Folder path",
                                                dcc.Input(
                                                    id="icr_folder_path",
                                                    name="icr_folder_path",
                                                    type="text",
                                                    autoComplete="on",
                                                    placeholder="e.g. D:\\ICR\\2024-05",
                                                    style={"width": "100%"},
                                                ),
                                                grow=True,
                                            ),
                                            html.Button("Scan folder", id="icr_scan_folder", n_clicks=0),
                                        ],
                                        className="icr-row",
                                    ),
                                    dcc.Store(id="icr_scanned_folder", storage_type="memory"),
                                    field(
                                        "Measurements",
                                        dcc.Dropdown(id="icr_folder_measurements", options=[], value=[], multi=True, placeholder="Scan a folder, then select measurements"),
                                        style={"marginTop": "10px"},
                                    ),
                                    html.Div(
                                        [
                                            html.Button("Select all", id="icr_folder_select_all", n_clicks=0),
                                            html.Button("Import selected measurements", id="icr_import_folder", n_clicks=0, className="icr-btn-primary"),
                                        ],
                                        className="icr-row",
                                        style={"marginTop": "10px"},
                                    ),
                                    html.Div(id="icr_folder_message", style={"marginTop": "10px", "whiteSpace": "pre-wrap", "fontSize": "13px"}),
                                    html.Div(
                                        [
                                            html.Button(
                                                "Show import details",
                                                id="icr_folder_details_toggle",
                                                n_clicks=0,
                                                title="Expand to review the per-file import feedback",
                                                className="icr-btn-ghost",
                                                style={"marginTop": "10px"},
                                            ),
                                            html.Div(
                                                id="icr_folder_details_container",
                                                className="icr-hint",
                                                style={"display": "none", "marginTop": "8px", "whiteSpace": "pre-wrap", "maxHeight": "220px", "overflowY": "auto"},
                                                children=[html.Div(id="icr_folder_details")],
                                            ),
                                        ]
                                    ),
                                ],
                                className="icr-split-col",
                            ),
                        ],
                        className="icr-split",
                    ),
                ],
                className="icr-analysis-panel",
            ),
            dcc.Store(id="icr_groups_store", storage_type="memory", data=[]),
            dcc.Store(id="icr_average_groups", storage_type="memory", data={}),
            dcc.Store(id="icr_uploads_store", storage_type="memory", data={}),
            dcc.Store(id="icr_series_styles_store", storage_type="memory", data={}),
            dcc.Store(id="icr_gdl_options_store", storage_type="memory", data={}),
            dcc.Store(id="icr_series_order_store", storage_type="memory", data=[]),
            dcc.Store(id="icr_order_refresh_store", storage_type="memory", data=0),
            dcc.Store(id="icr_separator_counter_store", storage_type="memory", data=0),
            dcc.Store(id="icr_group_colors_store", storage_type="memory", data={}),
            dcc.Store(id="icr_refresh_store", storage_type="memory", data=0),
            # ------------------------------------------------- average measurements
            html.Div(
                [
                    html.Div("Average measurements", className="icr-panel-title"),
                    html.Div(
                        "Each measurement contributes equally at each pressure. Error bars show the standard deviation between measurements.",
                        className="icr-hint",
                    ),
                    html.Div(
                        [
                            field(
                                "Name",
                                dcc.Input(id="icr_average_name", type="text", placeholder="Name for averaged measurement", style={"width": "100%"}),
                                style={"flex": "1 1 220px"},
                            ),
                            field(
                                "Measurements to average",
                                dcc.Dropdown(id="icr_average_members", options=[], value=[], multi=True, placeholder="Select measurements to average"),
                                style={"flex": "3 1 320px"},
                            ),
                            html.Button("Create average", id="icr_average_create", n_clicks=0, className="icr-btn-primary"),
                        ],
                        className="icr-row",
                    ),
                    html.Div(id="icr_average_message", style={"marginTop": "8px"}),
                ],
                className="icr-analysis-panel",
            ),
            # ---------------------------------------------------------- traces
            html.Div(
                [
                    html.H4("Trace Options"),
                    html.Div(
                        [
                            field(
                                "Color scheme",
                                dcc.Dropdown(
                                    id="icr_color_scheme",
                                    options=[
                                        {"label": "Default", "value": "default"},
                                        {"label": "Plotly Bold", "value": "plotly_bold"},
                                    ],
                                    value="plotly_bold",
                                    clearable=False,
                                    style={"width": "200px"},
                                ),
                            ),
                            field(
                                "Plot meas. (all)",
                                inline(
                                    html.Button(
                                        "Select all",
                                        id="icr_series_show_all_btn",
                                        n_clicks=0,
                                        title="Tick 'Plot meas.' for every measurement",
                                    ),
                                    html.Button(
                                        "Deselect all",
                                        id="icr_series_hide_all_btn",
                                        n_clicks=0,
                                        title="Untick 'Plot meas.' for every measurement",
                                    ),
                                ),
                            ),
                            field(
                                "Bar plot grouping",
                                html.Button("Add separator", id="icr_add_separator_btn", n_clicks=0),
                            ),
                        ],
                        className="icr-row",
                    ),
                    html.Div(
                        "Name: legend label  ·  Color: line color  ·  Dash: line style  ·  Width: line thickness  ·  Opacity: line transparency",
                        className="icr-hint",
                        style={"margin": "12px 0"},
                    ),
                    html.Div(id="icr_series_controls"),
                ],
                className="icr-style-panel",
            ),
            # ------------------------------------------------------ GDL options
            html.Div(
                [
                    html.H4("GDL Options"),
                    html.Div(
                        [
                            html.Button(
                                "Show GDL Options",
                                id="icr_gdl_options_toggle",
                                n_clicks=0,
                                title="Expand to configure the GDL measurements per group",
                                className="icr-btn-ghost",
                            ),
                            html.Div(id="icr_gdl_options_summary", className="icr-hint", style={"margin": 0}),
                        ],
                        className="icr-inline",
                        style={"flexWrap": "wrap"},
                    ),
                    html.Div(
                        id="icr_gdl_options_container",
                        style={"display": "none", "marginTop": "12px"},
                        children=[
                            html.Div(
                                "Set the BoT / EoT trace names, hide a GDL pair from the plots, or pick its colors. Click Update Plot to apply changes.",
                                className="icr-hint",
                            ),
                            html.Div(id="icr_gdl_options_controls"),
                        ],
                    ),
                ],
                className="icr-style-panel",
            ),
            # ----------------------------------------------------- plot options
            html.Div(
                [
                    html.Div("Plot Options", className="icr-panel-title"),
                    html.Div(
                        [
                            option_group(
                                "Legend",
                                field(
                                    "Position (x / y)",
                                    inline(
                                        dcc.Input(id="icr_legend_x", type="number", value=0.98, step=0.01, style={"width": "100px"}),
                                        dcc.Input(id="icr_legend_y", type="number", value=0.98, step=0.01, style={"width": "100px"}),
                                    ),
                                ),
                                field(
                                    "Preset",
                                    dcc.RadioItems(
                                        id="icr_legend_preset",
                                        options=[
                                            {"label": "beside plot", "value": "default"},
                                            {"label": "top left", "value": "top_left"},
                                            {"label": "top right", "value": "top_right"},
                                        ],
                                        value="default",
                                        inline=True,
                                    ),
                                ),
                                dcc.Checklist(
                                    id="icr_hide_legend",
                                    options=[{"label": "Hide legend", "value": "on"}],
                                    value=[],
                                    inline=True,
                                ),
                            ),
                            option_group(
                                "Axes",
                                field(
                                    "Y min / Y max",
                                    inline(
                                        dcc.Input(id="icr_y_min", type="number", value=0, placeholder="auto", style={"width": "100px"}),
                                        dcc.Input(id="icr_y_max", type="number", placeholder="auto", style={"width": "100px"}),
                                    ),
                                ),
                                field(
                                    "X min / X max",
                                    inline(
                                        dcc.Input(id="icr_x_min", type="number", value=0, placeholder="auto", style={"width": "100px"}),
                                        dcc.Input(id="icr_x_max", type="number", placeholder="auto", style={"width": "100px"}),
                                    ),
                                ),
                            ),
                            option_group(
                                "Line plots",
                                field(
                                    "Line-Plot Preset",
                                    dcc.RadioItems(
                                        id="icr_line_size_preset",
                                        options=[
                                            {"label": "Standard", "value": "default"},
                                            {"label": "Large", "value": "large"},
                                        ],
                                        value="default",
                                        inline=True,
                                    ),
                                ),
                                field(
                                    "Line plot (W × H)",
                                    inline(
                                        dcc.Input(id="icr_line_width", type="number", min=400, max=2000, step=50, value=800, style={"width": "100px"}),
                                        dcc.Input(id="icr_line_height", type="number", min=300, max=2000, step=50, value=600, style={"width": "100px"}),
                                    ),
                                ),
                            ),
                            option_group(
                                "Bar plots",
                                field(
                                    "Bar-Plot Preset",
                                    dcc.RadioItems(
                                        id="icr_bar_size_preset",
                                        options=[
                                            {"label": "Standard", "value": "default"},
                                            {"label": "Large", "value": "large"},
                                        ],
                                        value="default",
                                        inline=True,
                                    ),
                                ),
                                field(
                                    "Bar plot (W × H)",
                                    inline(
                                        dcc.Input(id="icr_bar_width", type="number", min=300, max=2000, step=50, value=800, style={"width": "100px"}),
                                        dcc.Input(id="icr_bar_height", type="number", min=300, max=2000, step=50, value=600, style={"width": "100px"}),
                                    ),
                                ),
                                html.Div(
                                    [
                                        dcc.Checklist(
                                            id="icr_bar_no_gap",
                                            options=[{"label": "No gap between separators", "value": "on"}],
                                            value=[],
                                        ),
                                        dcc.Checklist(
                                            id="icr_show_bar_labels",
                                            options=[{"label": "Show bar values and errors", "value": "on"}],
                                            value=["on"],
                                        ),
                                    ],
                                    className="icr-stacked",
                                ),
                            ),
                            option_group(
                                "Display",
                                html.Div(
                                    [
                                        dcc.Checklist(
                                            id="icr_hide_titles",
                                            options=[{"label": "Hide graph titles", "value": "on"}],
                                            value=["on"],
                                        ),
                                        dcc.Checklist(
                                            id="icr_hide_line_grid",
                                            options=[{"label": "Remove grid from line and bar plots", "value": "on"}],
                                            value=[],
                                        ),
                                        dcc.Checklist(
                                            id="icr_show_average_points",
                                            options=[{"label": "Averages: show individual measurement means", "value": "on"}],
                                            value=[],
                                        ),
                                    ],
                                    className="icr-stacked",
                                ),
                            ),
                        ],
                        className="icr-option-grid",
                    ),
                ],
                className="icr-analysis-panel",
            ),
            # ------------------------------------------------- analysis options
            html.Div(
                [
                    html.Div("Analysis Options", className="icr-panel-title"),
                    html.Div(
                        [
                            field(
                                "Bulk Resistance (Needle)",
                                dcc.RadioItems(
                                    id="icr_calc_mode",
                                    options=[
                                        {"label": "yes", "value": "needle"},
                                        {"label": "no", "value": "no_needle"},
                                    ],
                                    value="no_needle",
                                    inline=True,
                                    style={"minHeight": "36px", "display": "flex", "alignItems": "center"},
                                ),
                            ),
                            field(
                                "Thermal Correction",
                                dcc.RadioItems(
                                    id="icr_thermo_correction",
                                    options=[
                                        {"label": "yes", "value": "yes"},
                                        {"label": "no", "value": "no"},
                                    ],
                                    value="yes",
                                    inline=True,
                                    style={"minHeight": "36px", "display": "flex", "alignItems": "center"},
                                ),
                            ),
                            field(
                                "Bar pressure",
                                dcc.Dropdown(
                                    id="icr_bar_pressure",
                                    options=[{"label": "10 bar", "value": 10}],
                                    value=10,
                                    clearable=False,
                                    style={"width": "150px"},
                                ),
                            ),
                            field(
                                "Measurement area [cm²]",
                                dcc.Input(
                                    id="icr_measurement_area",
                                    type="number",
                                    value=DEFAULT_MEASUREMENT_AREA_CM2,
                                    min=0.01,
                                    step=0.01,
                                    style={"width": "140px"},
                                ),
                            ),
                            field(
                                "Resistance units",
                                dcc.Checklist(
                                    id="icr_area_specific",
                                    options=[{"label": "Area-specific resistance", "value": "on"}],
                                    value=["on"],
                                    inline=True,
                                ),
                            ),
                            field(
                                "Bulk resistance thickness",
                                inline(
                                    dcc.Checklist(
                                        id="icr_bulk_thickness_specific",
                                        options=[{"label": "Thickness-specific", "value": "on"}],
                                        value=[],
                                    ),
                                    dcc.Input(
                                        id="icr_bulk_thickness_mm",
                                        type="number",
                                        placeholder="Thickness [mm]",
                                        min=0.001,
                                        step=0.001,
                                        disabled=True,
                                        style={"width": "145px"},
                                    ),
                                ),
                            ),
                            field(
                                "Fixed Bulk Resistance (current units)",
                                inline(
                                    dcc.Checklist(
                                        id="icr_fixed_tpr_enabled",
                                        options=[{"label": "on", "value": "on"}],
                                        value=["on"],
                                    ),
                                    dcc.Input(
                                        id="icr_fixed_tpr",
                                        type="number",
                                        value=0,
                                        min=0,
                                        step=0.1,
                                        style={"width": "120px"},
                                    ),
                                ),
                            ),
                        ],
                        className="icr-row",
                        style={"gap": "14px 28px"},
                    ),
                ],
                className="icr-analysis-panel icr-panel-calc",
            ),
            html.Div(
                [
                    html.Button(
                        "Update Plot",
                        id="icr_update_button",
                        n_clicks=0,
                        className="icr-update-button",
                    ),
                    html.Button(
                        "Download all plots (SVG)",
                        id="icr_download_all_plots",
                        n_clicks=0,
                        className="icr-update-button",
                        title="Download the ICR, total-resistance, and TPR line and bar plots as one ZIP file",
                    ),
                    field(
                        "SVG ZIP name",
                        dcc.Input(
                            id="icr_plot_zip_name",
                            type="text",
                            placeholder="e.g. experiment_01",
                            autoComplete="off",
                            style={"width": "190px"},
                        ),
                        title="Optional: this name is used for the ZIP file and as a prefix for every SVG inside it",
                    ),
                    html.Button(
                        "Export plotted data (CSV)",
                        id="icr_export_plot_data",
                        n_clicks=0,
                        className="icr-update-button",
                        title="Export the data currently shown in all plots",
                    ),
                    html.Div(id="icr_status_message"),
                    dcc.Store(id="icr_download_all_plots_trigger", storage_type="memory"),
                    dcc.Download(id="icr_export_plot_data_download"),
                ],
                className="icr-update-bar",
            ),
            # ------------------------------------------------------------ plots
            html.Div("Results", className="icr-section-heading"),
            # Total resistance row
            html.Div(
                [
                    plot_card("Total Resistance", "icr_total_line_plot", header_id="icr_total_line_header"),
                    plot_card("Total Resistance @ 10 bar", "icr_total_bar_plot", header_id="icr_total_bar_header"),
                ],
                className="icr-plot-row",
            ),
            # TPR row: Total Resistance - GDL correction
            html.Div(
                [
                    plot_card("TPR vs. Pressure", "icr_tpr_line_plot"),
                    plot_card("TPR @ 10 bar", "icr_tpr_bar_plot", header_id="icr_tpr_bar_header"),
                ],
                className="icr-plot-row",
            ),
            # ICR row: line plot left, bar plot right
            html.Div(
                [
                    plot_card("ICR vs. Pressure", "icr_plot", header_id="icr_line_plot_header"),
                    plot_card("ICR @ 10 bar", "icr_bar_plot", header_id="icr_bar_plot_header"),
                ],
                className="icr-plot-row",
            ),
            # Bulk resistance row (needle mode only)
            html.Div(
                [
                    plot_card("Bulk Resistance vs. Pressure", "icr_needle_line_plot"),
                    plot_card("Bulk Resistance", "icr_needle_bar_plot"),
                ],
                id="icr_needle_bar_container",
                className="icr-plot-row",
                style={"display": "none"},
            ),
            # GDL row
            html.Div(
                [
                    plot_card("GDL Resistance", "icr_gdl_line_plot"),
                    plot_card("GDL Resistance @ 10 bar", "icr_gdl_bar_plot", header_id="icr_gdl_bar_header"),
                ],
                className="icr-plot-row",
            ),
            html.Div("Measurement comparison", className="icr-section-heading"),
            html.Div(
                field(
                    "Measurement",
                    dcc.Dropdown(
                        id="icr_measurement_components_series",
                        options=[],
                        value=None,
                        clearable=False,
                        placeholder="Select a plotted measurement",
                        style={"width": "420px"},
                    ),
                ),
                className="icr-plot-controls",
                style={"maxWidth": "420px", "margin": "0 auto 10px"},
            ),
            html.Div(
                [
                    plot_card(
                        "Resistance components vs. Pressure",
                        "icr_measurement_components_plot",
                    ),
                    plot_card(
                        "Resistance components @ 10 bar",
                        "icr_measurement_components_bar_plot",
                    ),
                ],
                className="icr-plot-row",
            ),
            html.Div("Cycle analysis", className="icr-section-heading"),
            html.Div(
                [
                    plot_card(
                        "ICR by cycle",
                        "icr_cycle_icr_plot",
                        header_id="icr_cycle_icr_header",
                        controls=field(
                            "Cycle measurement",
                            dcc.Dropdown(
                                id="icr_cycle_measurement",
                                options=[],
                                value=None,
                                clearable=False,
                                placeholder="Select a measurement",
                                style={"width": "420px"},
                            ),
                        ),
                    ),
                    plot_card(
                        "ICR by current",
                        "icr_current_density_plot",
                        header_id="icr_current_density_header",
                        controls=field(
                            "Cycle for current plot",
                            dcc.Dropdown(
                                id="icr_current_cycle",
                                options=[],
                                value=None,
                                clearable=False,
                                placeholder="Select a cycle",
                                style={"width": "220px"},
                            ),
                        ),
                    ),
                ],
                className="icr-plot-row",
            ),
            # Bulk resistance cycle pair (needle mode only)
            html.Div(
                [
                    plot_card(
                        "Bulk Resistance by cycle",
                        "icr_cycle_tpr_plot",
                        card_id="icr_cycle_tpr_container",
                        style={"display": "none"},
                    ),
                    plot_card(
                        "Bulk Resistance by current",
                        "icr_tpr_current_plot",
                        card_id="icr_tpr_current_container",
                        style={"display": "none"},
                    ),
                ],
                className="icr-plot-row",
            ),
        ],
        id="icr_page_root",
        className="icr-page",
    )


@callback(
    Output("icr_page_root", "className"),
    Input("icr_dark_mode", "value"),
    Input("icr_laptop_mode", "value"),
)
def set_icr_theme(dark_value, laptop_value):
    classes = ["icr-page"]
    if "dark" in (dark_value or []):
        classes.append("icr-dark")
    if "laptop" in (laptop_value or []):
        classes.append("icr-laptop")
    return " ".join(classes)


@callback(
    Output("icr_measurement_area", "style"),
    Input("icr_uploads_store", "data"),
    Input("icr_measurement_area", "value"),
    Input("icr_area_specific", "value"),
)
def highlight_measurement_area_mismatches(uploads_store, analysis_area, area_specific):
    """Flag files whose recorded area differs from the analysis-wide setting."""
    base_style = {"width": "140px"}
    try:
        analysis_area = float(analysis_area)
    except (TypeError, ValueError):
        return base_style
    if "on" not in (area_specific or []):
        return base_style

    mismatches = []
    for group, group_data in (uploads_store or {}).items():
        for filename, metadata in ((group_data or {}).get("measurements") or {}).items():
            try:
                frame = read_tabular_bytes(decode_dcc_upload(metadata["contents"]))
                if "measuring area / cm2" not in frame:
                    continue
                file_areas = pd.to_numeric(
                    frame["measuring area / cm2"], errors="coerce"
                ).dropna().unique()
            except (KeyError, OSError, UnicodeError, ValueError, pd.errors.ParserError):
                continue
            for file_area in file_areas:
                if abs(float(file_area) - analysis_area) > 1e-6:
                    mismatches.append(f"{group} / {filename}: {float(file_area):g} cm²")

    if not mismatches:
        return base_style
    warning_style = {
        **base_style,
        "border": "2px solid #d97706",
        "backgroundColor": "#fff7ed",
    }
    return warning_style


clientside_callback(
    ClientsideFunction(namespace="icrDownloads", function_name="downloadAllPlots"),
    Output("icr_download_all_plots_trigger", "data"),
    Input("icr_download_all_plots", "n_clicks"),
    State("icr_plot_zip_name", "value"),
    prevent_initial_call=True,
)


def plot_data_rows(figures):
    """Turn the current Plotly traces into portable, long-form CSV rows."""
    rows = []
    for (graph_id, plot_name), figure in zip(PLOT_DATA_EXPORTS, figures):
        for trace_index, trace in enumerate((figure or {}).get("data") or []):
            if trace.get("visible") in (False, "legendonly"):
                continue
            x_values = list(trace.get("x") or [])
            y_values = list(trace.get("y") or [])
            error_values = list((trace.get("error_y") or {}).get("array") or [])
            point_count = max(len(x_values), len(y_values), len(error_values), 0)
            if not point_count:
                continue
            trace_name = trace.get("name") or f"Trace {trace_index + 1}"
            for point_index in range(point_count):
                rows.append({
                    "plot": plot_name,
                    "plot_id": graph_id,
                    "trace": trace_name,
                    "trace_type": trace.get("type", "scatter"),
                    "point_index": point_index,
                    "x": x_values[point_index] if point_index < len(x_values) else None,
                    "y": y_values[point_index] if point_index < len(y_values) else None,
                    "error_y": error_values[point_index] if point_index < len(error_values) else None,
                })
    return rows


@callback(
    Output("icr_export_plot_data_download", "data"),
    Input("icr_export_plot_data", "n_clicks"),
    *[State(graph_id, "figure") for graph_id, _ in PLOT_DATA_EXPORTS],
    prevent_initial_call=True,
)
def export_plot_data(_clicks, *figures):
    frame = pd.DataFrame(plot_data_rows(figures), columns=[
        "plot", "plot_id", "trace", "trace_type", "point_index", "x", "y", "error_y",
    ])
    return dcc.send_data_frame(frame.to_csv, "icr_plot_data.csv", index=False)


@callback(
    Output("icr_folder_measurements", "options"),
    Output("icr_folder_measurements", "value"),
    Output("icr_scanned_folder", "data"),
    Output("icr_folder_message", "children"),
    Input("icr_scan_folder", "n_clicks"),
    State("icr_folder_path", "value"),
    prevent_initial_call=True,
)
def scan_folder_callback(n_clicks, folder):
    if not is_authenticated():
        return [], [], None, "Please log in to import files."
    try:
        if not folder or not folder.strip():
            raise ValueError("Enter a folder path.")
        matches, warnings = scan_measurement_folder(folder)
        options = [
            {"label": f"{name} | GDL: {match['before'].name} → {match['after'].name}", "value": name}
            for name, match in matches.items()
        ]
        message = f"Found {len(options)} measurements with matching GDL files."
        if warnings:
            message += "\n" + "\n".join(warnings)
        return options, [], str(Path(folder).expanduser().resolve()), message
    except (OSError, ValueError) as exc:
        return [], [], None, f"Cannot scan folder: {exc}"


@callback(
    Output("icr_folder_measurements", "value", allow_duplicate=True),
    Input("icr_folder_select_all", "n_clicks"),
    State("icr_folder_measurements", "options"),
    prevent_initial_call=True,
)
def select_all_folder_measurements(n_clicks, options):
    return [option["value"] for option in (options or [])]


@callback(
    Output("icr_groups_store", "data", allow_duplicate=True),
    Output("icr_uploads_store", "data", allow_duplicate=True),
    Output("icr_refresh_store", "data", allow_duplicate=True),
    Output("icr_folder_message", "children", allow_duplicate=True),
    Output("icr_folder_details", "children"),
    Input("icr_import_folder", "n_clicks"),
    State("icr_scanned_folder", "data"),
    State("icr_folder_measurements", "value"),
    State("icr_groups_store", "data"),
    State("icr_uploads_store", "data"),
    State("icr_refresh_store", "data"),
    prevent_initial_call=True,
)
def import_folder_measurements(n_clicks, folder, selected_names, groups, uploads, refresh):
    if not is_authenticated():
        return no_update, no_update, no_update, "Please log in to import files.", no_update
    if not folder or not selected_names:
        return no_update, no_update, no_update, "Scan a folder and select measurements first.", no_update
    try:
        matches, _ = scan_measurement_folder(folder)
        groups = list(groups or [])
        uploads = dict(uploads or {})
        messages = []
        imported_count = 0
        already_count = 0
        skipped_count = 0
        for name in selected_names:
            match = matches.get(name)
            if not match:
                messages.append(f"Skipped {name}: matching files are unavailable.")
                skipped_count += 1
                continue
            try:
                def encode_file(path):
                    return "data:text/plain;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
                measurement = encode_file(match["measurement"])
                before = encode_file(match["before"])
                after = encode_file(match["after"])
            except OSError as exc:
                messages.append(f"Skipped {name}: {exc}")
                skipped_count += 1
                continue
            before_data = {"filename": match["before"].name, "contents": before}
            after_data = {"filename": match["after"].name, "contents": after}
            group = next((
                existing for existing, data in uploads.items()
                if data.get("gdl_before") == before_data and data.get("gdl_after") == after_data
            ), None)
            if group is None:
                base = sanitize_group_name(f"{match['before'].stem}_{match['after'].stem}") or "gdl_group"
                group = base
                suffix = 2
                while group in groups or group in uploads:
                    group = f"{base}_{suffix}"
                    suffix += 1
                groups.append(group)
                uploads[group] = {"gdl_before": before_data, "gdl_after": after_data, "measurements": {}}
            else:
                uploads[group] = dict(uploads[group])
                uploads[group]["measurements"] = dict(uploads[group].get("measurements") or {})
                if group not in groups:
                    groups.append(group)
            measurement_files = uploads[group]["measurements"]
            if name in measurement_files and measurement_files[name].get("contents") == measurement:
                messages.append(f"Already imported {name} in group '{group}'.")
                already_count += 1
                continue
            imported_name = unique_filename(measurement_files, name)
            measurement_files[imported_name] = {"contents": measurement}
            messages.append(f"Imported {imported_name} into group '{group}': {match['before'].name} → {match['after'].name}.")
            imported_count += 1

        def plural(count, word):
            return f"{count} {word}" if count == 1 else f"{count} {word}s"

        summary_parts = []
        if imported_count:
            summary_parts.append(f"Imported {plural(imported_count, 'measurement')}")
        if already_count:
            summary_parts.append(f"{plural(already_count, 'measurement')} already imported")
        if skipped_count:
            summary_parts.append(f"{plural(skipped_count, 'file')} skipped")
        summary = " · ".join(summary_parts) or "Nothing imported."
        if skipped_count:
            summary += " — see import details."
        return sorted(groups), uploads, int(refresh or 0) + 1, summary, "\n".join(messages)
    except (OSError, ValueError) as exc:
        return no_update, no_update, no_update, f"Cannot import folder: {exc}", no_update


@callback(
    Output("icr_folder_details_container", "style"),
    Output("icr_folder_details_toggle", "children"),
    Input("icr_folder_details_toggle", "n_clicks"),
    State("icr_folder_details_container", "style"),
    prevent_initial_call=True,
)
def toggle_folder_details(_clicks, style):
    style = dict(style or {})
    collapsed = style.get("display") == "none"
    style["display"] = "block" if collapsed else "none"
    return style, ("Hide import details" if collapsed else "Show import details")


@callback(
    Output("icr_average_members", "options"),
    Input("icr_uploads_store", "data"),
)
def average_member_options(uploads):
    return [{"label": f"{group} / {name}", "value": series_key(group, name)}
            for group, data in (uploads or {}).items()
            for name in (data.get("measurements") or {})]


@callback(
    Output("icr_average_groups", "data"),
    Output("icr_average_message", "children"),
    Input("icr_average_create", "n_clicks"),
    Input("icr_clear_all_btn", "n_clicks"),
    State("icr_average_name", "value"),
    State("icr_average_members", "value"),
    State("icr_average_groups", "data"),
    prevent_initial_call=True,
)
def create_average(n_clicks, clear_clicks, name, members, averages):
    if ctx.triggered_id == "icr_clear_all_btn":
        return {}, ""
    name = (name or "").strip()
    members = list(dict.fromkeys(members or []))
    if not name or len(members) < 2:
        return no_update, "Enter a name and select at least two measurements."
    averages = dict(averages or {})
    if name in averages:
        return no_update, "An average with this name already exists."
    averages[name] = members
    return averages, f"Created average '{name}'."


@callback(
    Output("icr_groups_store", "data"),
    Output("icr_action_msg", "children"),
    Input("icr_add_group_btn", "n_clicks"),
    State("icr_new_group_name", "value"),
    State("icr_groups_store", "data"),
    prevent_initial_call=True,
)
def add_group(n_clicks, new_name, groups):
    groups = list(groups or [])
    safe = sanitize_group_name(new_name)

    if not safe:
        return groups, html.Div("Please provide a valid group name.", className="icr-msg-error")
    if safe in groups:
        return groups, html.Div(f"Group '{safe}' already exists.", style={"color": "#555"})

    groups.append(safe)
    groups = sorted(set(groups))
    return groups, html.Div(f"Created group '{safe}'.", className="icr-msg-success")


@callback(
    Output("icr_groups_store", "data", allow_duplicate=True),
    Output("icr_uploads_store", "data", allow_duplicate=True),
    Output("icr_series_styles_store", "data", allow_duplicate=True),
    Output("icr_group_colors_store", "data", allow_duplicate=True),
    Output("icr_refresh_store", "data", allow_duplicate=True),
    Output("icr_action_msg", "children", allow_duplicate=True),
    Input("icr_clear_all_btn", "n_clicks"),
    prevent_initial_call=True,
)
def clear_all(n_clicks):
    return [], {}, {}, {}, 0, html.Div("Cleared groups, uploads and styles (in-memory).", className="icr-hint")


@callback(
    Output("icr_uploads_store", "data"),
    Output("icr_refresh_store", "data"),
    Output("icr_action_msg", "children", allow_duplicate=True),
    Input({"type": "icr_group_upload", "group": ALL, "slot": ALL}, "contents"),
    State({"type": "icr_group_upload", "group": ALL, "slot": ALL}, "filename"),
    State({"type": "icr_group_upload", "group": ALL, "slot": ALL}, "id"),
    State("icr_uploads_store", "data"),
    State("icr_refresh_store", "data"),
    prevent_initial_call=True,
)
def handle_group_upload(all_contents, all_filenames, all_ids, uploads_store, refresh_counter):
    uploads_store = uploads_store or {}
    refresh_counter = int(refresh_counter or 0)

    # Re-rendering the group cards fires this callback with empty uploads:
    # that is not a failed upload, so leave the message alone.
    if not all_contents or all(contents is None for contents in all_contents):
        return no_update, no_update, no_update

    messages = []
    any_saved = False

    for contents, filenames, id_ in zip(all_contents, all_filenames, all_ids):
        group = id_["group"]
        slot = id_["slot"]
        uploads_store.setdefault(group, {})

        if slot in {"gdl_before", "gdl_after"}:
            pairs = normalize_upload_list(contents, filenames)
            if not pairs:
                continue
            contents_value, filename = pairs[0]
            if filename is None:
                continue
            ext = ("." + str(filename).split(".")[-1]).lower() if "." in str(filename) else ""
            if ext != ".txt":
                messages.append(f"Skipped '{filename}' (unsupported type).")
                continue
            uploads_store[group][slot] = {"contents": contents_value, "filename": str(filename)}
            messages.append(f"Set {slot} for group '{group}' to '{filename}'.")
            any_saved = True
            continue

        if slot == "measurements":
            if contents is None:
                continue
            uploads_store[group].setdefault("measurements", {})
            measurement_files = uploads_store[group]["measurements"]
            for contents_value, filename in normalize_upload_list(contents, filenames):
                if filename is None:
                    continue
                ext = ("." + str(filename).split(".")[-1]).lower() if "." in str(filename) else ""
                if ext != ".txt":
                    messages.append(f"Skipped '{filename}' (unsupported type).")
                    continue
                final_name = unique_filename(measurement_files, str(filename))
                measurement_files[final_name] = {"contents": contents_value}
                messages.append(f"Added '{final_name}' to group '{group}'.")
                any_saved = True

    if not any_saved:
        return no_update, no_update, html.Div("No files added.", className="icr-msg-error")

    return uploads_store, refresh_counter + 1, html.Div(" | ".join(messages), className="icr-hint")


@callback(
    Output("icr_group_cards_container", "children"),
    Output("icr_group_colors_store", "data"),
    Output("icr_import_summary", "children"),
    Input("icr_groups_store", "data"),
    Input("icr_uploads_store", "data"),
    Input("icr_refresh_store", "data"),
)
def render_groups(groups, uploads_store, _refresh):
    cards, group_color_map = build_group_cards(groups or [], uploads_store or {})
    n_groups = len(groups or [])
    n_measurements = sum(len((data or {}).get("measurements") or {}) for data in (uploads_store or {}).values())
    if n_groups:
        group_word = "group" if n_groups == 1 else "groups"
        meas_word = "measurement" if n_measurements == 1 else "measurements"
        summary = f"{n_groups} {group_word} · {n_measurements} {meas_word} imported — expand to review files."
    else:
        summary = "No measurements imported yet."
    return cards, group_color_map, summary


@callback(
    Output("icr_import_feedback_container", "style"),
    Output("icr_import_feedback_toggle", "children"),
    Input("icr_import_feedback_toggle", "n_clicks"),
    State("icr_import_feedback_container", "style"),
    prevent_initial_call=True,
)
def toggle_import_feedback(_clicks, style):
    style = dict(style or {})
    collapsed = style.get("display") == "none"
    style["display"] = "block" if collapsed else "none"
    return style, ("Hide imported measurements" if collapsed else "Show imported measurements")


@callback(
    Output("icr_fixed_tpr_enabled", "value"),
    Output("icr_project_pending", "data", allow_duplicate=True),
    Input("icr_calc_mode", "value"),
    State("icr_project_pending", "data"),
    prevent_initial_call="initial_duplicate",
)
def sync_fixed_tpr_default(calc_mode, pending):
    # A project load sets Bulk Resistance (Needle) and keeps its saved Fixed Bulk Resistance choice.
    if pending and "icr_fixed_tpr_enabled" in pending:
        return pending["icr_fixed_tpr_enabled"], None
    # Fixed bulk resistance is deactivated by default with Bulk Resistance
    # (Needle) = yes and activated by default with Bulk Resistance (Needle) = no.
    return ([] if calc_mode == "needle" else ["on"]), no_update


@callback(
    Output("icr_fixed_tpr", "disabled"),
    Input("icr_fixed_tpr_enabled", "value"),
)
def toggle_fixed_tpr_input(value):
    return not value


@callback(
    Output("icr_bulk_thickness_mm", "disabled"),
    Input("icr_bulk_thickness_specific", "value"),
)
def toggle_bulk_thickness_input(value):
    return "on" not in (value or [])


@callback(
    Output("icr_gdl_options_controls", "children"),
    Output("icr_gdl_options_summary", "children"),
    Input("icr_groups_store", "data"),
    Input("icr_uploads_store", "data"),
    Input("icr_refresh_store", "data"),
    State("icr_gdl_options_store", "data"),
)
def render_gdl_options(groups, uploads_store, _refresh, options):
    options = options or {}
    uploads_store = uploads_store or {}
    cards = []
    shown_groups = 0
    for gdl_index, group in enumerate(sorted(groups or []), start=1):
        group_data = uploads_store.get(group) or {}
        gdl_before = group_data.get("gdl_before") or {}
        gdl_after = group_data.get("gdl_after") or {}
        if not gdl_before or not gdl_after:
            continue
        opts = options.get(group) or {}
        default_prefix = f"gdl{gdl_index:02d}"
        bot_name = opts.get("bot_name") or f"{default_prefix}_BoT"
        eot_name = opts.get("eot_name") or f"{default_prefix}_EoT"
        shown_groups += 1
        cards.append(
            html.Div(
                [
                    html.Div(group, style={"fontWeight": "bold"}),
                    html.Div(
                        f"BoT: {gdl_before.get('filename', '(no file)')}  ·  EoT: {gdl_after.get('filename', '(no file)')}",
                        style={"fontSize": "11px", "color": "#444", "marginTop": "2px"},
                    ),
                    html.Div(
                        [
                            html.Div(
                                [
                                    html.Label("BoT name", style={"fontSize": "12px"}),
                                    dcc.Input(
                                        id={"type": "icr_gdl_bot_name", "group": group},
                                        type="text",
                                        value=bot_name,
                                        debounce=True,
                                        style={"width": "170px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                [
                                    html.Label("EoT name", style={"fontSize": "12px"}),
                                    dcc.Input(
                                        id={"type": "icr_gdl_eot_name", "group": group},
                                        type="text",
                                        value=eot_name,
                                        debounce=True,
                                        style={"width": "170px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                dcc.Checklist(
                                    id={"type": "icr_gdl_visible", "group": group},
                                    options=[{"label": "Plot in GDL plots", "value": "on"}],
                                    value=["on"] if opts.get("visible", True) else [],
                                ),
                                style={"display": "flex", "alignItems": "center"},
                            ),
                            html.Div(
                                [
                                    html.Label("BoT color", style={"fontSize": "12px"}),
                                    dcc.Dropdown(
                                        id={"type": "icr_gdl_bot_color", "group": group},
                                        options=COLOR_OPTIONS,
                                        value=opts.get("bot_color") or "black",
                                        clearable=False,
                                        style={"width": "150px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                [
                                    html.Label("EoT color", style={"fontSize": "12px"}),
                                    dcc.Dropdown(
                                        id={"type": "icr_gdl_eot_color", "group": group},
                                        options=COLOR_OPTIONS,
                                        value=opts.get("eot_color") or "black",
                                        clearable=False,
                                        style={"width": "150px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                        ],
                        style={"display": "flex", "gap": "18px", "flexWrap": "wrap", "alignItems": "end", "marginTop": "8px"},
                    ),
                ],
                className="icr-gdl-card",
            )
        )
    if shown_groups:
        group_word = "group" if shown_groups == 1 else "groups"
        summary = f"{shown_groups} {group_word} with GDL files — click Update Plot to apply changes."
    else:
        summary = "No GDL measurements imported yet."
    return cards, summary


@callback(
    Output("icr_gdl_options_store", "data"),
    Input({"type": "icr_gdl_bot_name", "group": ALL}, "value"),
    Input({"type": "icr_gdl_eot_name", "group": ALL}, "value"),
    Input({"type": "icr_gdl_visible", "group": ALL}, "value"),
    Input({"type": "icr_gdl_bot_color", "group": ALL}, "value"),
    Input({"type": "icr_gdl_eot_color", "group": ALL}, "value"),
    State({"type": "icr_gdl_bot_name", "group": ALL}, "id"),
    State({"type": "icr_gdl_eot_name", "group": ALL}, "id"),
    State({"type": "icr_gdl_visible", "group": ALL}, "id"),
    State({"type": "icr_gdl_bot_color", "group": ALL}, "id"),
    State({"type": "icr_gdl_eot_color", "group": ALL}, "id"),
    State("icr_gdl_options_store", "data"),
    prevent_initial_call=True,
)
def update_gdl_options(bot_name_values, eot_name_values, visible_values, bot_values, eot_values,
                       bot_name_ids, eot_name_ids, vis_ids, bot_ids, eot_ids, options):
    if not ctx.triggered_id:
        return no_update
    options = dict(options or {})
    for value, comp_id in zip(bot_name_values, bot_name_ids):
        if isinstance(comp_id, dict) and comp_id.get("group") and value:
            options.setdefault(comp_id["group"], {})["bot_name"] = str(value).strip()
    for value, comp_id in zip(eot_name_values, eot_name_ids):
        if isinstance(comp_id, dict) and comp_id.get("group") and value:
            options.setdefault(comp_id["group"], {})["eot_name"] = str(value).strip()
    for value, comp_id in zip(visible_values, vis_ids):
        if isinstance(comp_id, dict) and comp_id.get("group"):
            options.setdefault(comp_id["group"], {})["visible"] = bool(value)
    for value, comp_id in zip(bot_values, bot_ids):
        if isinstance(comp_id, dict) and comp_id.get("group") and value:
            options.setdefault(comp_id["group"], {})["bot_color"] = value
    for value, comp_id in zip(eot_values, eot_ids):
        if isinstance(comp_id, dict) and comp_id.get("group") and value:
            options.setdefault(comp_id["group"], {})["eot_color"] = value
    return options


@callback(
    Output("icr_gdl_options_container", "style"),
    Output("icr_gdl_options_toggle", "children"),
    Input("icr_gdl_options_toggle", "n_clicks"),
    State("icr_gdl_options_container", "style"),
    prevent_initial_call=True,
)
def toggle_gdl_options(_clicks, style):
    style = dict(style or {})
    collapsed = style.get("display") == "none"
    style["display"] = "block" if collapsed else "none"
    return style, ("Hide GDL Options" if collapsed else "Show GDL Options")


@callback(
    Output("icr_legend_x", "value"),
    Output("icr_legend_y", "value"),
    Output("icr_project_pending", "data", allow_duplicate=True),
    Input("icr_legend_preset", "value"),
    State("icr_project_pending", "data"),
    prevent_initial_call=True,
)
def apply_legend_preset(preset, pending):
    # A project load restores the saved position, not the preset's default.
    if pending and "icr_legend_x" in pending:
        return pending.get("icr_legend_x"), pending.get("icr_legend_y"), None
    return (*legend_preset_position(preset), no_update)


def legend_preset_position(preset):
    if preset == "top_left":
        return 0.02, 0.98
    if preset == "top_right":
        return 0.98, 0.98
    if preset == "default":
        return 0.98, 0.98
    return no_update, no_update


# Plot sizes (W x H) per preset.  "default" is sized so that a line plot and
# a bar plot fit side by side: 24-inch screens (1920 px) by default, 13-inch
# laptops (about 1280 px) in Laptop mode.  "large" is an export size.
LINE_SIZE_PRESETS = {
    "default": {"desktop": (800, 600), "laptop": (580, 435)},
    "large": {"desktop": (1400, 800), "laptop": (1400, 800)},
}
BAR_SIZE_PRESETS = {
    "default": {"desktop": (800, 600), "laptop": (580, 435)},
    "large": {"desktop": (1400, 1000), "laptop": (1400, 1000)},
}


def preset_size(presets, preset, laptop):
    sizes = presets.get(preset)
    if not sizes:
        return no_update, no_update
    return sizes["laptop" if laptop else "desktop"]


@callback(
    Output("icr_line_width", "value"),
    Output("icr_line_height", "value"),
    Output("icr_bar_width", "value"),
    Output("icr_bar_height", "value"),
    Output("icr_order_refresh_store", "data", allow_duplicate=True),
    Output("icr_project_pending", "data", allow_duplicate=True),
    Input("icr_line_size_preset", "value"),
    Input("icr_bar_size_preset", "value"),
    Input("icr_laptop_mode", "value"),
    State("icr_order_refresh_store", "data"),
    State("icr_project_pending", "data"),
    prevent_initial_call="initial_duplicate",
)
def apply_size_presets(line_preset, bar_preset, laptop_value, refresh_counter, pending):
    laptop = "laptop" in (laptop_value or [])
    trigger = ctx.triggered_id
    if pending and trigger in ("icr_line_size_preset", "icr_bar_size_preset"):
        # A project load sets the presets: keep its saved sizes, not the presets' defaults.
        return (
            pending.get("icr_line_width", no_update),
            pending.get("icr_line_height", no_update),
            pending.get("icr_bar_width", no_update),
            pending.get("icr_bar_height", no_update),
            no_update,
            None,
        )
    line_size = preset_size(LINE_SIZE_PRESETS, line_preset, laptop)
    bar_size = preset_size(BAR_SIZE_PRESETS, bar_preset, laptop)
    if trigger == "icr_line_size_preset":
        return (*line_size, no_update, no_update, no_update, no_update)
    if trigger == "icr_bar_size_preset":
        return (no_update, no_update, *bar_size, no_update, no_update)
    if trigger == "icr_laptop_mode":
        # Switching the screen mode resizes both plot types and redraws the plots.
        return (*line_size, *bar_size, int(refresh_counter or 0) + 1, no_update)
    # Initial load: apply the (persisted) screen mode without redrawing.
    return (*line_size, *bar_size, no_update, no_update)


@callback(
    Output("icr_series_styles_store", "data", allow_duplicate=True),
    Input({"type": "icr_series_name", "key": ALL}, "value"),
    Input({"type": "icr_series_color", "key": ALL}, "value"),
    Input({"type": "icr_series_dash", "key": ALL}, "value"),
    Input({"type": "icr_series_width", "key": ALL}, "value"),
    Input({"type": "icr_series_opacity", "key": ALL}, "value"),
    Input({"type": "icr_bar_pattern", "key": ALL}, "value"),
    Input({"type": "icr_series_error", "key": ALL}, "value"),
    Input({"type": "icr_series_cycles", "key": ALL}, "value"),
    Input({"type": "icr_series_currents", "key": ALL}, "value"),
    Input({"type": "icr_series_visible", "key": ALL}, "value"),
    State({"type": "icr_series_name", "key": ALL}, "id"),
    State({"type": "icr_series_color", "key": ALL}, "id"),
    State({"type": "icr_series_dash", "key": ALL}, "id"),
    State({"type": "icr_series_width", "key": ALL}, "id"),
    State({"type": "icr_series_opacity", "key": ALL}, "id"),
    State({"type": "icr_bar_pattern", "key": ALL}, "id"),
    State({"type": "icr_series_error", "key": ALL}, "id"),
    State({"type": "icr_series_cycles", "key": ALL}, "id"),
    State({"type": "icr_series_currents", "key": ALL}, "id"),
    State({"type": "icr_series_visible", "key": ALL}, "id"),
    State("icr_series_styles_store", "data"),
    prevent_initial_call=True,
)
def update_series_styles(names, colors, dashes, widths, opacities, bar_patterns, errors, cycles, currents, visibility,
                         name_ids, color_ids, dash_ids, width_ids, opacity_ids,
                         bar_pattern_ids, error_ids, cycle_ids, current_ids, visibility_ids, store):
    store = dict(store or {})

    for v, i_ in zip(names or [], name_ids or []):
        key = i_.get("key")
        if not key:
            continue
        store.setdefault(key, {})
        store[key]["name"] = v or ""

    for v, i_ in zip(colors or [], color_ids or []):
        key = i_.get("key")
        if not key:
            continue
        store.setdefault(key, {})
        store[key]["color"] = v

    for v, i_ in zip(dashes or [], dash_ids or []):
        key = i_.get("key")
        if not key:
            continue
        store.setdefault(key, {})
        store[key]["dash"] = v

    for v, i_ in zip(widths or [], width_ids or []):
        key = i_.get("key")
        if not key:
            continue
        try:
            width_value = int(v)
        except (TypeError, ValueError):
            width_value = 2
        store.setdefault(key, {})
        store[key]["width"] = max(1, min(width_value, 10))

    for v, i_ in zip(opacities or [], opacity_ids or []):
        key = i_.get("key")
        if not key:
            continue
        store.setdefault(key, {})
        store[key]["opacity"] = float(v)

    for v, i_ in zip(bar_patterns or [], bar_pattern_ids or []):
        key = i_.get("key")
        if not key:
            continue
        store.setdefault(key, {})
        store[key]["icr_bar_pattern"] = v

    for v, i_ in zip(errors or [], error_ids or []):
        key = i_.get("key")
        if not key:
            continue
        store.setdefault(key, {})
        store[key]["show_error"] = bool(v)

    for values, ids, field in ((cycles, cycle_ids, "selected_cycles"), (currents, current_ids, "selected_currents")):
        for value, item_id in zip(values or [], ids or []):
            key = item_id.get("key")
            if key:
                store.setdefault(key, {})[field] = value or []

    for value, item_id in zip(visibility or [], visibility_ids or []):
        key = item_id.get("key")
        if key:
            store.setdefault(key, {})["visible"] = "show" in (value or [])

    return store


@callback(
    Output({"type": "icr_series_visible", "key": ALL}, "value"),
    Input("icr_series_show_all_btn", "n_clicks"),
    Input("icr_series_hide_all_btn", "n_clicks"),
    State({"type": "icr_series_visible", "key": ALL}, "id"),
    prevent_initial_call=True,
)
def toggle_all_series_visible(show_clicks, hide_clicks, ids):
    """Select or deselect the 'Plot meas.' checkbox of every measurement series."""
    if ctx.triggered_id == "icr_series_show_all_btn":
        return [["show"]] * len(ids or [])
    if ctx.triggered_id == "icr_series_hide_all_btn":
        return [[]] * len(ids or [])
    return no_update


# -------------------------
# Series order
# -------------------------
@callback(
    Output("icr_series_order_store", "data", allow_duplicate=True),
    Output("icr_order_refresh_store", "data", allow_duplicate=True),
    Input({"type": "icr_series_move", "direction": ALL, "key": ALL}, "n_clicks"),
    State({"type": "icr_series_move", "direction": ALL, "key": ALL}, "id"),
    State("icr_series_order_store", "data"),
    State("icr_order_refresh_store", "data"),
    prevent_initial_call=True,
)
def reorder_series(_clicks, move_ids, order_store, refresh_counter):
    if not ctx.triggered_id:
        return no_update, no_update
    order = list(order_store or [])
    move_id = ctx.triggered_id
    if not isinstance(move_id, dict):
        return no_update, no_update
    key = move_id.get("key")
    direction = move_id.get("direction")
    if not key or key not in order:
        return no_update, no_update
    idx = order.index(key)
    if direction == "up" and idx > 0:
        order[idx - 1], order[idx] = order[idx], order[idx - 1]
    elif direction == "down" and idx < len(order) - 1:
        order[idx + 1], order[idx] = order[idx], order[idx + 1]
    else:
        return no_update, no_update
    refresh_counter = int(refresh_counter or 0)
    return order, refresh_counter + 1


@callback(
    Output("icr_series_order_store", "data", allow_duplicate=True),
    Output("icr_order_refresh_store", "data", allow_duplicate=True),
    Output("icr_separator_counter_store", "data"),
    Input("icr_add_separator_btn", "n_clicks"),
    State("icr_series_order_store", "data"),
    State("icr_order_refresh_store", "data"),
    State("icr_separator_counter_store", "data"),
    prevent_initial_call=True,
)
def add_separator(n_clicks, order_store, refresh_counter, separator_counter):
    if not n_clicks:
        return no_update, no_update, no_update
    order = list(order_store or [])
    counter = int(separator_counter or 0) + 1
    key = f"__sep__{counter}"
    order.append(key)
    refresh_counter = int(refresh_counter or 0)
    return order, refresh_counter + 1, counter


@callback(
    Output("icr_series_controls", "children"),
    Output("icr_series_styles_store", "data"),
    Output("icr_series_order_store", "data", allow_duplicate=True),
    Output("icr_plot", "figure"),
    Output("icr_bar_plot", "figure"),
    Output("icr_bar_pressure", "options"),
    Output("icr_needle_bar_plot", "figure"),
    Output("icr_needle_line_plot", "figure"),
    Output("icr_needle_bar_container", "style"),
    Output("icr_gdl_line_plot", "figure"),
    Output("icr_gdl_bar_plot", "figure"),
    Output("icr_total_line_plot", "figure"),
    Output("icr_total_bar_plot", "figure"),
    Output("icr_measurement_components_series", "options"),
    Output("icr_measurement_components_series", "value"),
    Output("icr_measurement_components_plot", "figure"),
    Output("icr_measurement_components_bar_plot", "figure"),
    Output("icr_cycle_measurement", "options"),
    Output("icr_cycle_measurement", "value"),
    Output("icr_cycle_icr_plot", "figure"),
    Output("icr_current_cycle", "options"),
    Output("icr_current_cycle", "value"),
    Output("icr_current_density_plot", "figure"),
    Output("icr_cycle_tpr_plot", "figure"),
    Output("icr_cycle_tpr_container", "style"),
    Output("icr_status_message", "children"),
    Output("icr_bar_plot_header", "children"),
    Output("icr_gdl_bar_header", "children"),
    Output("icr_total_bar_header", "children"),
    Output("icr_total_line_header", "children"),
    Output("icr_line_plot_header", "children"),
    Output("icr_cycle_icr_header", "children"),
    Output("icr_current_density_header", "children"),
    Output("icr_tpr_current_plot", "figure"),
    Output("icr_tpr_current_container", "style"),
    Output("icr_tpr_line_plot", "figure"),
    Output("icr_tpr_bar_plot", "figure"),
    Output("icr_tpr_bar_header", "children"),
    Input("icr_update_button", "n_clicks"),
    Input("icr_order_refresh_store", "data"),
    Input("icr_bar_pressure", "value"),
    Input("icr_color_scheme", "value"),
    Input("icr_measurement_components_series", "value"),
    Input("icr_cycle_measurement", "value"),
    Input("icr_current_cycle", "value"),
    Input("icr_average_groups", "data"),
    State("icr_uploads_store", "data"),
    State("icr_group_colors_store", "data"),
    State({"type": "icr_file_selector", "group": ALL, "file": ALL}, "value"),
    State({"type": "icr_file_selector", "group": ALL, "file": ALL}, "id"),
    State("icr_series_styles_store", "data"),
    State("icr_series_order_store", "data"),
    State("icr_gdl_options_store", "data"),
    State("icr_calc_mode", "value"),
    State("icr_thermo_correction", "value"),
    State("icr_legend_x", "value"),
    State("icr_legend_y", "value"),
    State("icr_hide_legend", "value"),
    State("icr_hide_titles", "value"),
    State("icr_hide_line_grid", "value"),
    State("icr_y_min", "value"),
    State("icr_y_max", "value"),
    State("icr_x_min", "value"),
    State("icr_x_max", "value"),
    State("icr_measurement_area", "value"),
    State("icr_area_specific", "value"),
    State("icr_bulk_thickness_specific", "value"),
    State("icr_bulk_thickness_mm", "value"),
    State("icr_fixed_tpr", "value"),
    State("icr_fixed_tpr_enabled", "value"),
    State("icr_line_width", "value"),
    State("icr_line_height", "value"),
    State("icr_bar_width", "value"),
    State("icr_bar_height", "value"),
    State("icr_bar_no_gap", "value"),
    State("icr_show_bar_labels", "value"),
    State("icr_show_average_points", "value"),
    prevent_initial_call=True,
)
def update_plot(
    n_clicks,
    _order_refresh,
    bar_pressure,
    color_scheme,
    component_measurement,
    cycle_measurement,
    current_cycle,
    average_groups,
    uploads_store,
    group_colors,
    selected_values,
    selected_ids,
    style_store,
    series_order_store,
    gdl_options_store,
    calc_mode,
    thermo_correction,
    legend_x,
    legend_y,
    hide_legend,
    hide_titles,
    hide_line_grid,
    y_min,
    y_max,
    x_min,
    x_max,
    measurement_area,
    area_specific,
    bulk_thickness_specific,
    bulk_thickness_mm,
    fixed_tpr,
    fixed_tpr_enabled,
    line_width,
    line_height,
    bar_width,
    bar_height,
    bar_no_gap,
    show_bar_labels,
    show_average_points,
):
    fig = go.Figure()
    bar_fig = go.Figure()
    needle_line_fig = go.Figure()
    needle_bar_fig = go.Figure()
    gdl_line_fig = go.Figure()
    gdl_bar_fig = go.Figure()
    total_line_fig = go.Figure()
    total_bar_fig = go.Figure()
    measurement_components_fig = go.Figure()
    measurement_components_bar_fig = go.Figure()
    tpr_line_fig = go.Figure()  # TPR = Total Resistance - GDL correction
    tpr_bar_fig = go.Figure()
    cycle_icr_fig = go.Figure()
    current_density_fig = go.Figure()
    tpr_current_fig = go.Figure()
    cycle_tpr_fig = go.Figure()
    selected = selected_series_map(selected_values, selected_ids)
    # Measurements whose group card has not been rendered yet (e.g. right after
    # loading a project) have no checkbox: include them.
    for group_name, group_data in (uploads_store or {}).items():
        for file_name in ((group_data or {}).get("measurements") or {}):
            selected.setdefault(series_key(group_name, file_name), True)
    use_needle = calc_mode == "needle"
    thermo_correction = (thermo_correction or "yes") != "no"
    measurement_area = (
        DEFAULT_MEASUREMENT_AREA_CM2
        if measurement_area is None
        else float(measurement_area)
    )
    if measurement_area <= 0:
        measurement_area = DEFAULT_MEASUREMENT_AREA_CM2
    area_specific = "on" in (area_specific or [])
    bulk_thickness_specific = "on" in (bulk_thickness_specific or [])
    try:
        bulk_thickness_mm = float(bulk_thickness_mm)
    except (TypeError, ValueError):
        bulk_thickness_mm = None
    bulk_thickness_specific = bool(bulk_thickness_specific and bulk_thickness_mm and bulk_thickness_mm > 0)
    resistance_unit = "mOhm*cm²" if area_specific else "mOhm"
    bulk_resistance_unit = "mOhm/mm" if bulk_thickness_specific else resistance_unit
    fixed_tpr = 0.0 if fixed_tpr is None else float(fixed_tpr)
    fixed_tpr_enabled = bool(fixed_tpr_enabled)
    fixed_bulk_plot_value = fixed_tpr
    if bulk_thickness_specific:
        fixed_bulk_plot_value = fixed_tpr / (measurement_area if area_specific else 1) / bulk_thickness_mm
    total_name = "Total Resistance"

    def apply_resistance_axis_titles():
        for chart in (fig, bar_fig, cycle_icr_fig, current_density_fig):
            chart.update_yaxes(title_text=f"ICR [{resistance_unit}]")
        for chart in (total_line_fig, total_bar_fig):
            chart.update_yaxes(title_text=f"Total R [{resistance_unit}]")
        for chart in (tpr_line_fig, tpr_bar_fig):
            chart.update_yaxes(title_text=f"TPR [{resistance_unit}]")
        for chart in (needle_line_fig, needle_bar_fig, cycle_tpr_fig, tpr_current_fig):
            chart.update_yaxes(title_text=f"Bulk R [{bulk_resistance_unit}]")
        for chart in (gdl_line_fig, gdl_bar_fig):
            chart.update_yaxes(title_text=f"GDL [{resistance_unit}]")
        measurement_components_fig.update_layout(yaxis_title=f"Resistance [{resistance_unit}]")
        measurement_components_bar_fig.update_layout(yaxis_title=f"Resistance [{resistance_unit}]")
        if bulk_thickness_specific and component_has_bulk:
            measurement_components_fig.update_layout(yaxis2_title=f"Bulk R [{bulk_resistance_unit}]")
            measurement_components_bar_fig.update_layout(yaxis2_title=f"Bulk R [{bulk_resistance_unit}]")
    # A bulk-resistance correction is applied to the ICR values when the measured
    # needle is used or a non-zero fixed bulk resistance is active.
    fixed_tpr_applied = fixed_tpr_enabled and fixed_tpr != 0
    tpr_correction_used = fixed_tpr_applied or (use_needle and not fixed_tpr_enabled)
    icr_name = "ICR (bulk corr.)" if tpr_correction_used else "ICR"
    series_data, gdl_data, errors = collect_measurements(
        uploads_store or {},
        selected,
        use_needle=use_needle,
        measurement_area=measurement_area,
        area_specific=area_specific,
        bulk_thickness_specific=bulk_thickness_specific,
        bulk_thickness_mm=bulk_thickness_mm,
        thermo_correction=thermo_correction,
        series_styles=style_store,
        fixed_tpr=fixed_tpr,
        fixed_tpr_enabled=fixed_tpr_enabled,
    )
    for average_name, members in (average_groups or {}).items():
        average_key = series_key("__averages__", average_name)
        average_styles = {member: (style_store or {}).get(average_key, {}) for member in members}
        member_data, _, member_errors = collect_measurements(
            uploads_store or {}, {member: True for member in members}, use_needle=use_needle,
            measurement_area=measurement_area, area_specific=area_specific,
            bulk_thickness_specific=bulk_thickness_specific, bulk_thickness_mm=bulk_thickness_mm,
            thermo_correction=thermo_correction,
            series_styles=average_styles, fixed_tpr=fixed_tpr,
            fixed_tpr_enabled=fixed_tpr_enabled,
        )
        missing = [member for member in members if member not in member_data]
        if missing:
            errors.append(f"Average '{average_name}' unavailable: missing or invalid measurements: {', '.join(missing)}")
            errors.extend(member_errors)
            continue
        series_data[average_key] = average_measurements(average_name, [member_data[member] for member in members])
    style_store = dict(style_store or {})
    average_display_names = {
        series_key("__averages__", average_name): average_name
        for average_name in (average_groups or {})
    }
    series_order_store = list(series_order_store or [])
    group_colors = group_colors or {}
    legend_x = 0.98 if legend_x is None else float(legend_x)
    legend_y = 0.98 if legend_y is None else float(legend_y)
    legend_xanchor = "left" if legend_x <= 0.5 else "right"
    line_width = line_width or 800
    line_height = line_height or 600
    bar_width = bar_width or 800
    bar_height = bar_height or 600
    bar_pressure = 10 if bar_pressure is None else float(bar_pressure)
    show_legend = "on" not in (hide_legend or [])
    show_titles = "on" not in (hide_titles or [])
    show_line_grid = "on" not in (hide_line_grid or [])
    bar_gap = 0 if bar_no_gap else 0.2
    y_range = [float(y_min) if y_min is not None else None, float(y_max) if y_max is not None else None]
    x_range = [float(x_min) if x_min is not None else None, float(x_max) if x_max is not None else None]
    show_bar_labels = "on" in (show_bar_labels or [])
    show_average_points = "on" in (show_average_points or [])

    controls = []
    color_options = COLOR_SCHEMES.get(color_scheme or "default", COLOR_OPTIONS)
    palette = [opt["value"] for opt in color_options] or ["black"]

    series_keys = list(series_data.keys())
    cycle_options = [
        {
            "label": f"{data['group']} / {data['filename']}",
            "value": key,
        }
        for key, data in series_data.items()
        if data.get("cycles") and style_store.get(key, {}).get("visible", True)
    ]
    cycle_keys = [option["value"] for option in cycle_options]
    selected_cycle_key = cycle_measurement if cycle_measurement in cycle_keys else (
        cycle_keys[0] if cycle_keys else None
    )
    cycle_data = series_data.get(selected_cycle_key, {}) if selected_cycle_key else {}
    available_cycles = sorted({entry["cycle"] for entry in cycle_data.get("current_density", [])})
    current_cycle_options = [{"label": f"Cycle {number}", "value": number} for number in available_cycles]
    selected_current_cycle = current_cycle if current_cycle in available_cycles else (available_cycles[0] if available_cycles else None)
    cycle_colors = palette
    for cycle_index, cycle in enumerate(cycle_data.get("cycles", [])):
        cycle_color = cycle_colors[cycle_index % len(cycle_colors)]
        cycle_label = f"Cycle {cycle['cycle']}"
        cycle_icr_fig.add_trace(
            go.Scatter(
                x=cycle["pressure"],
                y=cycle["icr_mean"],
                mode="lines+markers",
                name=cycle_label,
                line=dict(color=cycle_color, width=2),
                marker=dict(color=cycle_color),
            )
        )
        if use_needle and "tpr_mean" in cycle:
            cycle_tpr_fig.add_trace(
                go.Scatter(
                    x=cycle["pressure"],
                    y=cycle["tpr_mean"],
                    mode="lines+markers",
                    name=cycle_label,
                    line=dict(color=cycle_color, width=2),
                    marker=dict(color=cycle_color),
                )
            )
    density_colors = [option["value"] for option in COLOR_SCHEMES["plotly_bold"]]
    current_series = [entry for entry in cycle_data.get("current_density", []) if entry["cycle"] == selected_current_cycle]
    for density_index, density in enumerate(current_series):
        density_color = density_colors[density_index % len(density_colors)]
        density_label = f"{density['current']:g} mA"
        current_density_fig.add_trace(
            go.Scatter(
                x=density["pressure"],
                y=density["icr_mean"],
                mode="lines+markers",
                name=density_label,
                line=dict(color=density_color, width=2),
                marker=dict(color=density_color),
            )
        )
        if use_needle and density.get("tpr_mean"):
            tpr_current_fig.add_trace(
                go.Scatter(
                    x=density["pressure"],
                    y=density["tpr_mean"],
                    mode="lines+markers",
                    name=density_label,
                    line=dict(color=density_color, width=2),
                    marker=dict(color=density_color),
                )
            )
    available_pressures = sorted({
        float(pressure)
        for data in series_data.values()
        for pressure in data.get("p_rounded", [])
    } | {
        float(pressure)
        for data in gdl_data.values()
        for pressure in data.get("before_pressure", []) + data.get("after_pressure", [])
    })
    pressure_options = [
        {"label": f"{pressure:g} bar", "value": pressure}
        for pressure in available_pressures
    ] or [{"label": "10 bar", "value": 10}]
    ordered_keys = []
    for key in series_order_store:
        if str(key).startswith("__sep__") or key in series_keys:
            ordered_keys.append(key)
    for key in series_keys:
        if key not in ordered_keys:
            ordered_keys.append(key)
    series_order_store = ordered_keys
    series_idx = 0
    used_names = {str(style.get("name", "")) for style in style_store.values()}
    next_default_name = 1
    bar_tickvals = []
    bar_ticktext = []

    for key in ordered_keys:
        if str(key).startswith("__sep__"):
            sep_label = f"sep-{key}"
            bar_tickvals.append(sep_label)
            bar_ticktext.append("")
            controls.append(
                html.Div(
                    [
                        html.Div("Separator", style={"fontWeight": "bold"}),
                        html.Div(
                            [
                                html.Button(
                                    "▲",
                                    id={"type": "icr_series_move", "direction": "up", "key": key},
                                    n_clicks=0,
                                    title="Move up",
                                    style={"width": "28px"},
                                ),
                                html.Button(
                                    "▼",
                                    id={"type": "icr_series_move", "direction": "down", "key": key},
                                    n_clicks=0,
                                    title="Move down",
                                    style={"width": "28px"},
                                ),
                            ],
                            style={"display": "flex", "flexDirection": "column", "gap": "4px"},
                        ),
                    ],
                    className="icr-separator-card",
                )
            )
            bar_fig.add_trace(
                go.Bar(
                    x=[sep_label],
                    y=[0],
                    showlegend=False,
                    marker=dict(color="rgba(0,0,0,0)"),
                    hoverinfo="skip",
                )
            )
            if use_needle:
                needle_bar_fig.add_trace(
                    go.Bar(
                        x=[sep_label],
                        y=[0],
                        showlegend=False,
                        marker=dict(color="rgba(0,0,0,0)"),
                        hoverinfo="skip",
                    )
                )
            continue

        data = series_data.get(key)
        if not data:
            continue
        group = data["group"]
        filename = data["filename"]

        if key not in style_store:
            default_name = average_display_names.get(key)
            if default_name is None:
                while f"{next_default_name:02d}" in used_names:
                    next_default_name += 1
                default_name = f"{next_default_name:02d}"
                next_default_name += 1
            used_names.add(default_name)
            style_store[key] = {
                "name": default_name,
                "color": palette[series_idx % len(palette)],
                "dash": "solid",
                "width": 2,
                "opacity": 1.0,
                "show_error": True,
                "icr_bar_pattern": "",
            }
        series_idx += 1

        styles = style_store[key]
        styles["opacity"] = nearest_opacity(styles.get("opacity", 1.0))
        background = group_colors.get(group, "#fafafa")
        label = styles.get("name") or filename

        group_data = (uploads_store or {}).get(group, {}) or {}
        gdl_names = " → ".join(
            name for name in (
                (group_data.get("gdl_before") or {}).get("filename"),
                (group_data.get("gdl_after") or {}).get("filename"),
            ) if name
        ) or "n/a"
        area = data.get("measurement_area_cm2")
        contact_area = data.get("contact_area_cm2")

        controls.append(
            html.Div(
                [
                    html.Div(
                        [
                            swatch(styles.get("color")),
                            html.Span(f" {filename}"),
                            html.Span(
                                f" (GDL correction: {gdl_names})",
                                style={"fontWeight": "normal", "fontSize": "12px"},
                            ),
                            html.Span(
                                f" [analysis area: {area:.2f} cm²]"
                                if area is not None
                                else " [analysis area: n/a]",
                                style={"fontWeight": "normal", "fontSize": "12px"},
                            ),
                            html.Span(
                                f" [contact area: {contact_area:.3f} cm²]"
                                if contact_area is not None
                                else " [contact area: n/a]",
                                style={"fontWeight": "normal", "fontSize": "12px"},
                            ),
                        ],
                        style={"fontWeight": "bold", "marginBottom": "6px", "display": "flex", "gap": "6px", "alignItems": "center", "flexWrap": "wrap"},
                    ),
                    html.Div(
                        [
                            html.Div(
                                [
                                    dcc.Checklist(
                                        id={"type": "icr_series_visible", "key": key},
                                        options=[{"label": "Plot meas.", "value": "show"}],
                                        value=["show"] if styles.get("visible", True) else [],
                                    ),
                                    dcc.Checklist(
                                        id={"type": "icr_series_error", "key": key},
                                        options=[{"label": "Plot err.", "value": "show"}],
                                        value=["show"] if styles.get("show_error") else [],
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column", "gap": "4px", "backgroundColor": "rgba(0, 0, 0, 0.06)", "padding": "6px 10px", "borderRadius": "5px"},
                            ),
                            html.Div(
                                [
                                    html.Label("Name"),
                                    dcc.Input(
                                        id={"type": "icr_series_name", "key": key},
                                        type="text",
                                        value=styles["name"],
                                        style={"width": "100%"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column", "flex": "1", "minWidth": "280px"},
                            ),
                            html.Div(
                                [
                                    html.Label("Cycles for ICR / Bulk R"),
                                    dcc.Dropdown(
                                        id={"type": "icr_series_cycles", "key": key},
                                        options=[{"label": f"Cycle {v}", "value": v} for v in data["available_cycles"]],
                                        value=styles.get("selected_cycles", data["available_cycles"]),
                                        multi=True,
                                        style={"minWidth": "180px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                [
                                    html.Label("Currents for analysis"),
                                    dcc.Dropdown(
                                        id={"type": "icr_series_currents", "key": key},
                                        options=[{"label": f"{v} mA", "value": v} for v in data["available_currents"]],
                                        value=styles.get("selected_currents", data["available_currents"]),
                                        multi=True,
                                        style={"minWidth": "180px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                [
                                    html.Button(
                                        "▲",
                                        id={"type": "icr_series_move", "direction": "up", "key": key},
                                        n_clicks=0,
                                        title="Move up",
                                        style={"width": "28px"},
                                    ),
                                    html.Button(
                                        "▼",
                                        id={"type": "icr_series_move", "direction": "down", "key": key},
                                        n_clicks=0,
                                        title="Move down",
                                        style={"width": "28px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column", "gap": "4px"},
                            ),
                            html.Div(
                                [
                                    html.Label("Color"),
                                    dcc.Dropdown(
                                        id={"type": "icr_series_color", "key": key},
                                        options=color_options,
                                        value=styles["color"],
                                        clearable=False,
                                        style={"minWidth": "140px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                [
                                    html.Label("Line style"),
                                    dcc.Dropdown(
                                        id={"type": "icr_series_dash", "key": key},
                                        options=DASH_OPTIONS,
                                        value=styles["dash"],
                                        clearable=False,
                                        style={"minWidth": "120px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                [
                                    html.Label("Line width"),
                                    dcc.Input(
                                        id={"type": "icr_series_width", "key": key},
                                        type="number",
                                        min=1,
                                        max=10,
                                        step=1,
                                        value=styles["width"],
                                        style={"width": "90px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                [
                                    html.Label("Opacity"),
                                    dcc.Dropdown(
                                        id={"type": "icr_series_opacity", "key": key},
                                        options=OPACITY_OPTIONS,
                                        value=styles.get("opacity", 1.0),
                                        clearable=False,
                                        style={"minWidth": "120px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                            html.Div(
                                [
                                    html.Label("Bar-Pattern"),
                                    dcc.Dropdown(
                                        id={"type": "icr_bar_pattern", "key": key},
                                        options=BAR_PATTERN_OPTIONS,
                                        value=styles.get("icr_bar_pattern", ""),
                                        clearable=False,
                                        style={"minWidth": "140px"},
                                    ),
                                ],
                                style={"display": "flex", "flexDirection": "column"},
                            ),
                        ],
                        style={"display": "flex", "gap": "12px", "flexWrap": "wrap", "alignItems": "end"},
                    ),
                ],
                className="icr-series-card",
                style={
                    "padding": "10px",
                    "marginBottom": "10px",
                    "border": "1px solid #ddd",
                    "borderRadius": "6px",
                    "background": background,
                },
            )
        )

        if not styles.get("visible", True):
            continue
        bar_tickvals.append(label)
        bar_ticktext.append(label)
        show_error = styles.get("show_error", False)
        error_y = dict(type="data", array=data["std"], visible=True) if show_error else None

        fig.add_trace(
            go.Scatter(
                x=data["p_rounded"],
                y=data["mean"],
                mode="lines+markers",
                name=label,
                line=dict(
                    color=styles.get("color", "black"),
                    dash=styles.get("dash", "solid"),
                    width=styles.get("width", 2),
                ),
                opacity=styles.get("opacity", 1.0),
                error_y=error_y,
            )
        )
        total_line_fig.add_trace(
            go.Scatter(
                x=data["p_rounded"],
                y=data["total_mean"],
                mode="lines+markers",
                name=label,
                line=dict(
                    color=styles.get("color", "black"),
                    dash=styles.get("dash", "solid"),
                    width=styles.get("width", 2),
                ),
                opacity=styles.get("opacity", 1.0),
                error_y=error_y,
            )
        )
        tpr_error_y = (
            dict(type="data", array=data.get("tp_std") or [], visible=True)
            if show_error else None
        )
        tpr_line_fig.add_trace(
            go.Scatter(
                x=data["p_rounded"],
                y=data.get("tp_mean") or [],
                mode="lines+markers",
                name=label,
                line=dict(
                    color=styles.get("color", "black"),
                    dash=styles.get("dash", "solid"),
                    width=styles.get("width", 2),
                ),
                opacity=styles.get("opacity", 1.0),
                error_y=tpr_error_y,
            )
        )

        label = styles.get("name") or filename
        bar_color = styles.get("color", "black")
        bar_pattern = styles.get("icr_bar_pattern", "")
        bar_opacity = styles.get("opacity", 1.0)

        if bar_pressure in data["p_rounded"]:
            idx_pressure = data["p_rounded"].index(bar_pressure)
            bar_fig.add_trace(
                go.Bar(
                    x=[label],
                    y=[data["mean"][idx_pressure]],
                    name=label,
                    marker=dict(color=bar_color, pattern=dict(shape=bar_pattern)),
                    opacity=bar_opacity,
                    error_y=dict(type="data", array=[data["std"][idx_pressure]], visible=show_error),
                )
            )
            total_bar_fig.add_trace(
                go.Bar(
                    x=[label],
                    y=[data["total_mean"][idx_pressure]],
                    name=label,
                    marker=dict(color=bar_color, pattern=dict(shape=bar_pattern)),
                    opacity=bar_opacity,
                    error_y=dict(type="data", array=[data["total_std"][idx_pressure]], visible=show_error),
                )
            )
            tp_means, tp_stds = data.get("tp_mean") or [], data.get("tp_std") or []
            if idx_pressure < len(tp_means):
                tpr_bar_fig.add_trace(
                    go.Bar(
                        x=[label],
                        y=[tp_means[idx_pressure]],
                        name=label,
                        marker=dict(color=bar_color, pattern=dict(shape=bar_pattern)),
                        opacity=bar_opacity,
                        error_y=dict(
                            type="data",
                            array=[tp_stds[idx_pressure] if idx_pressure < len(tp_stds) else None],
                            visible=show_error,
                        ),
                    )
                )
        if use_needle and data.get("needle_mean"):
            needle_error_y = (
                dict(type="data", array=data["needle_std"], visible=True)
                if show_error and data.get("needle_std") is not None
                else None
            )
            needle_line_fig.add_trace(
                go.Scatter(
                    x=data["p_rounded"],
                    y=data["needle_mean"],
                    mode="lines+markers",
                    name=label,
                    line=dict(
                        color=styles.get("color", "black"),
                        dash=styles.get("dash", "solid"),
                        width=styles.get("width", 2),
                    ),
                    opacity=styles.get("opacity", 1.0),
                    error_y=needle_error_y,
                )
            )
        if use_needle and data.get("needle_overall_mean") is not None:
            needle_bar_fig.add_trace(
                go.Bar(
                    x=[label],
                    y=[data["needle_overall_mean"]],
                    name=label,
                    marker=dict(color=bar_color, pattern=dict(shape=bar_pattern)),
                    opacity=bar_opacity,
                    error_y=dict(
                        type="data",
                        array=[data["needle_overall_std"]],
                        visible=show_error,
                    ),
                )
            )
        if show_average_points and data.get("average_members"):
            for chart, field, pressure_specific in (
                (bar_fig, "mean", True),
                (total_bar_fig, "total_mean", True),
                (tpr_bar_fig, "tp_mean", True),
                (needle_bar_fig, "needle_overall_mean", False),
            ):
                if chart is needle_bar_fig and not use_needle:
                    continue
                points = []
                for member in data["average_members"]:
                    if pressure_specific:
                        if bar_pressure not in member["p_rounded"]:
                            continue
                        idx = member["p_rounded"].index(bar_pressure)
                        values = member.get(field, [])
                        value = values[idx] if idx < len(values) else None
                    else:
                        value = member.get(field)
                    if value is not None and pd.notna(value):
                        points.append((member["filename"], value))
                if points:
                    center = len(bar_tickvals) - 1
                    offsets = [0] if len(points) == 1 else [0.5 * (i / (len(points) - 1) - 0.5) for i in range(len(points))]
                    chart.add_trace(go.Scatter(
                        x=[center + offset for offset in offsets],
                        y=[point[1] for point in points],
                        text=[point[0] for point in points],
                        mode="markers", showlegend=False,
                        marker=dict(size=10, color="#263746", line=dict(color="white", width=1.5)),
                        hovertemplate="%{text}<br>%{y:.2f}<extra></extra>",
                    ))

    if show_average_points and bar_tickvals:
        for chart in (bar_fig, total_bar_fig, tpr_bar_fig, needle_bar_fig):
            chart.update_traces(offsetgroup="measurements", selector=dict(type="bar"))
            chart.update_xaxes(type="category", categoryorder="array", categoryarray=bar_tickvals)

    gdl_bar_tickvals = []
    gdl_bar_ticktext = []
    gdl_options = gdl_options_store or {}
    gdl_shown = 0
    for gdl_index, group in enumerate(sorted(gdl_data), start=1):
        data = gdl_data[group]
        opts = gdl_options.get(group) or {}
        if not opts.get("visible", True):
            continue
        default_prefix = f"gdl{gdl_index:02d}"
        bot_name = opts.get("bot_name") or f"{default_prefix}_BoT"
        eot_name = opts.get("eot_name") or f"{default_prefix}_EoT"
        bot_color = opts.get("bot_color") or "black"
        eot_color = opts.get("eot_color") or "black"
        gdl_line_fig.add_trace(
            go.Scatter(
                x=data["before_pressure"],
                y=data["before_mean"],
                mode="lines+markers",
                name=bot_name,
                legendgroup=bot_name,
                showlegend=True,
                line=dict(color=bot_color, dash="solid"),
                opacity=1.0,
                error_y=dict(type="data", array=data["before_std"], visible=True),
            )
        )
        gdl_line_fig.add_trace(
            go.Scatter(
                x=data["after_pressure"],
                y=data["after_mean"],
                mode="lines+markers",
                name=eot_name,
                legendgroup=eot_name,
                showlegend=True,
                line=dict(color=eot_color, dash="dash"),
                opacity=0.5,
                error_y=dict(type="data", array=data["after_std"], visible=True),
            )
        )
        gdl_bar_tickvals.append(group)
        gdl_bar_ticktext.append(default_prefix)
        if bar_pressure in data["before_pressure"]:
            idx_before = data["before_pressure"].index(bar_pressure)
            gdl_bar_fig.add_trace(
                go.Bar(
                    x=[group],
                    y=[data["before_mean"][idx_before]],
                    name=bot_name,
                    legendgroup=bot_name,
                    showlegend=True,
                    marker=dict(color=bot_color),
                    opacity=1.0,
                    error_y=dict(type="data", array=[data["before_std"][idx_before]], visible=True),
                )
            )
        if bar_pressure in data["after_pressure"]:
            idx_after = data["after_pressure"].index(bar_pressure)
            gdl_bar_fig.add_trace(
                go.Bar(
                    x=[group],
                    y=[data["after_mean"][idx_after]],
                    name=eot_name,
                    legendgroup=eot_name,
                    showlegend=True,
                    marker=dict(color=eot_color, pattern=dict(shape="/")),
                    opacity=0.5,
                    error_y=dict(type="data", array=[data["after_std"][idx_after]], visible=True),
                )
            )
        gdl_shown += 1

    component_options = [
        {
            "label": f"{data['group']} / {data['filename']}",
            "value": key,
        }
        for key in ordered_keys
        if key in series_data and not str(key).startswith("__averages__")
        for data in [series_data[key]]
    ]
    component_keys = {option["value"] for option in component_options}
    selected_component_key = (
        component_measurement
        if component_measurement in component_keys
        else (component_options[0]["value"] if component_options else None)
    )
    component_data = series_data.get(selected_component_key) or {}
    component_has_bulk = False
    if component_data:
        component_traces = [
            ("Total", "total_mean", "total_std", "#1f77b4"),
            ("TPR", "tp_mean", "tp_std", "#ff7f0e"),
        ]
        if fixed_tpr_enabled and fixed_tpr:
            component_traces.append(("Bulk R (fixed)", None, None, "#d62728"))
        if component_data.get("needle_mean"):
            component_traces.append(("Bulk R (measured)", "needle_mean", "needle_std", "#d62728"))
        component_traces.append(("ICR", "mean", "std", "#2ca02c"))
        for label, value_key, error_key, color in component_traces:
            is_bulk_trace = label.startswith("Bulk R")
            component_has_bulk = component_has_bulk or is_bulk_trace
            values = (
                [fixed_bulk_plot_value] * len(component_data["p_rounded"])
                if value_key is None
                else component_data.get(value_key) or []
            )
            if not values:
                continue
            error_values = component_data.get(error_key) or [] if error_key else []
            measurement_components_fig.add_trace(
                go.Scatter(
                    x=component_data["p_rounded"],
                    y=values,
                    mode="lines+markers",
                    name=label,
                    line=dict(color=color, width=2),
                    marker=dict(color=color),
                    error_y=dict(type="data", array=error_values, visible=bool(error_values)) if error_values else None,
                    yaxis="y2" if is_bulk_trace and bulk_thickness_specific else "y",
                )
            )
            if 10 in component_data["p_rounded"]:
                pressure_index = component_data["p_rounded"].index(10)
                if pressure_index < len(values):
                    measurement_components_bar_fig.add_trace(
                        go.Bar(
                            x=[label],
                            y=[values[pressure_index]],
                            name=label,
                            marker=dict(color=color),
                            error_y=(
                                dict(type="data", array=[error_values[pressure_index]], visible=True)
                                if pressure_index < len(error_values) else None
                            ),
                            yaxis="y2" if is_bulk_trace and bulk_thickness_specific else "y",
                        )
                    )
    measurement_components_fig.update_layout(
        title=dict(text="Resistance components", x=0.5),
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        yaxis=dict(title="Resistance [mOhm*cm²]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="v", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=True,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    measurement_components_fig.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
    measurement_components_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")
    measurement_components_bar_fig.update_layout(
        title=dict(text="Resistance components @ 10 bar", x=0.5),
        xaxis=dict(title="resistance component", linecolor="black", mirror=True),
        yaxis=dict(title="Resistance [mOhm*cm²]", linecolor="black", mirror=True),
        showlegend=False,
        plot_bgcolor="white",
        barmode="group",
        bargap=0.2,
        width=bar_width,
        height=bar_height,
    )
    measurement_components_bar_fig.update_xaxes(showgrid=False)
    measurement_components_bar_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")
    if bulk_thickness_specific and component_has_bulk:
        measurement_components_fig.update_layout(
            yaxis2=dict(
                title=f"Bulk R [{bulk_resistance_unit}]",
                overlaying="y",
                side="right",
                showgrid=False,
            )
        )
        measurement_components_bar_fig.update_layout(
            yaxis2=dict(
                title=f"Bulk R [{bulk_resistance_unit}]",
                overlaying="y",
                side="right",
                showgrid=False,
            )
        )

    bar_charts = (bar_fig, total_bar_fig, tpr_bar_fig, needle_bar_fig, gdl_bar_fig, measurement_components_bar_fig)
    if show_bar_labels:
        for chart in bar_charts:
            for trace in chart.data:
                if not isinstance(trace, go.Bar) or not trace.y or trace.y[0] == 0:
                    continue
                value = float(trace.y[0])
                color = trace.marker.color if trace.marker and trace.marker.color else "black"
                error = None
                if trace.error_y and trace.error_y.array:
                    error = trace.error_y.array[0]
                error_text = f"±{float(error):.2f}" if error is not None and pd.notna(error) else "±n/a"
                trace.text = [f"{value:.2f}<br>({error_text})"]
                trace.textposition = "inside"
                trace.insidetextanchor = "middle"
                trace.textfont = dict(color=bar_label_color(color), size=16)
                if False and error is not None and pd.notna(error):
                    chart.add_annotation(
                        x=trace.x[0],
                        y=value + abs(float(error)),
                        text=f"±{float(error):.2f}",
                        showarrow=False,
                        font=dict(color="black", size=10),
                    )

    gdl_line_fig.update_layout(
        title=dict(text="GDL Resistance", x=0.5),
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        yaxis=dict(title="GDL [mOhm*cm²]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="v", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=True,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    gdl_line_fig.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
    gdl_line_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")
    gdl_bar_fig.update_layout(
        title=dict(text=f"GDL Resistance @ {bar_pressure:g} bar", x=0.5),
        xaxis=dict(title="measurement", linecolor="black", mirror=True),
        yaxis=dict(title="GDL [mOhm*cm²]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="h", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=True,
        plot_bgcolor="white",
        barmode="group",
        bargap=bar_gap,
        width=bar_width,
        height=bar_height,
    )
    gdl_bar_fig.update_xaxes(showgrid=False)
    if gdl_bar_tickvals:
        gdl_bar_fig.update_xaxes(tickmode="array", tickvals=gdl_bar_tickvals, ticktext=gdl_bar_ticktext)
    gdl_bar_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    total_line_fig.update_layout(
        title=dict(text=total_name, x=0.5),
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        yaxis=dict(title="Total R [mOhm*cm²]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="v", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    total_line_fig.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
    total_line_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    total_bar_fig.update_layout(
        title=dict(text=f"{total_name} @ {bar_pressure:g} bar", x=0.5),
        yaxis=dict(title="Total R [mOhm*cm²]", linecolor="black", mirror=True),
        xaxis=dict(title="measurement", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="h", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        barmode="group",
        bargap=bar_gap,
        width=bar_width,
        height=bar_height,
    )
    total_bar_fig.update_xaxes(showgrid=False)
    if bar_tickvals:
        total_bar_fig.update_xaxes(tickmode="array", tickvals=bar_tickvals, ticktext=bar_ticktext)
        total_bar_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    tpr_line_fig.update_layout(
        title=dict(text="TPR vs. Pressure", x=0.5),
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        yaxis=dict(title="TPR [mOhm*cm²]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="v", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    tpr_line_fig.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
    tpr_line_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    tpr_bar_fig.update_layout(
        title=dict(text=f"TPR @ {bar_pressure:g} bar", x=0.5),
        yaxis=dict(title="TPR [mOhm*cm²]", linecolor="black", mirror=True),
        xaxis=dict(title="measurement", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="h", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        barmode="group",
        bargap=bar_gap,
        width=bar_width,
        height=bar_height,
    )
    tpr_bar_fig.update_xaxes(showgrid=False)
    if bar_tickvals:
        tpr_bar_fig.update_xaxes(tickmode="array", tickvals=bar_tickvals, ticktext=bar_ticktext)
        tpr_bar_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    cycle_layout = dict(
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        legend=dict(
            bordercolor="black",
            borderwidth=1,
            orientation="v",
            yanchor="top",
            y=legend_y,
            xanchor=legend_xanchor,
            x=legend_x,
        ),
        showlegend=show_legend,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    cycle_icr_fig.update_layout(
        title=dict(text=f"{icr_name} by cycle", x=0.5),
        yaxis=dict(title="ICR [mOhm*cm²]", linecolor="black", mirror=True),
        **cycle_layout,
    )
    cycle_tpr_fig.update_layout(
        title=dict(text="Bulk Resistance by cycle", x=0.5),
        yaxis=dict(title="Bulk R [mOhm*cm²]", linecolor="black", mirror=True),
        **cycle_layout,
    )
    current_density_fig.update_layout(
        title=dict(text=f"{icr_name} by current", x=0.5),
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        yaxis=dict(title="ICR [mOhm*cm2]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="v", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=True,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    current_density_fig.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
    current_density_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")
    tpr_current_fig.update_layout(
        title=dict(text="Bulk Resistance by current", x=0.5),
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        yaxis=dict(title="Bulk R [mOhm*cm²]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="v", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=True,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    tpr_current_fig.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
    tpr_current_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")
    for chart in (cycle_icr_fig, cycle_tpr_fig):
        chart.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
        chart.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    all_charts = (fig, bar_fig, total_line_fig, total_bar_fig, tpr_line_fig, tpr_bar_fig, needle_line_fig, needle_bar_fig, gdl_line_fig, gdl_bar_fig, measurement_components_fig, measurement_components_bar_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig)
    for chart in all_charts:
        chart.update_xaxes(
            showline=True,
            linewidth=2,
            mirror="allticks",
            ticks="inside",
            ticklen=6,
            tickwidth=2,
            title_font=dict(size=16),
        )
        chart.update_yaxes(
            showline=True,
            linewidth=2,
            mirror="allticks",
            ticks="inside",
            ticklen=6,
            tickwidth=2,
            title_font=dict(size=16),
        )

    if not series_data:
        fig.update_layout(
            title=dict(text=f"{icr_name} vs. Pressure", x=0.5),
            xaxis=dict(title="pressure [bar]"),
            yaxis=dict(title="ICR [mOhm*cm²]"),
            width=line_width,
            height=line_height,
            showlegend=show_legend,
        )
        bar_fig.update_layout(
            title=dict(text=f"{icr_name} @ {bar_pressure:g} bar", x=0.5),
            yaxis=dict(title="ICR [mOhm*cm²]"),
            xaxis=dict(title="measurement"),
        legend=dict(bordercolor="black", borderwidth=1, orientation="h", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
            showlegend=show_legend,
            plot_bgcolor="white",
            bargap=bar_gap,
            width=bar_width,
            height=bar_height,
        )
        if bar_tickvals:
            bar_fig.update_xaxes(tickmode="array", tickvals=bar_tickvals, ticktext=bar_ticktext)
        bar_fig.update_layout(
            title=dict(text=f"{icr_name} @ {bar_pressure:g} bar", x=0.5),
            yaxis=dict(title="ICR [mOhm*cm²]"),
            xaxis=dict(title="measurement"),
        legend=dict(bordercolor="black", borderwidth=1, orientation="h", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
            showlegend=show_legend,
            plot_bgcolor="white",
            bargap=bar_gap,
            width=bar_width,
            height=bar_height,
        )
        if bar_tickvals:
            bar_fig.update_xaxes(tickmode="array", tickvals=bar_tickvals, ticktext=bar_ticktext)
        message = "Please add groups, GDL files, and measurements."
        if errors:
            message += " " + " | ".join(errors)
        needle_bar_fig.update_layout(
            title=dict(text="Bulk Resistance", x=0.5),
            yaxis=dict(title="Bulk R [mOhm*cm²]"),
            xaxis=dict(title="measurement"),
            width=bar_width,
            height=bar_height,
        )
        needle_line_fig.update_layout(
            title=dict(text="Bulk Resistance vs. Pressure", x=0.5),
            xaxis=dict(title="pressure [bar]"),
            yaxis=dict(title="Bulk R [mOhm*cm²]"),
            showlegend=show_legend,
            width=line_width,
            height=line_height,
        )
        tpr_current_fig.update_layout(
            title=dict(text="Bulk Resistance by current", x=0.5),
            xaxis=dict(title="pressure [bar]"),
            yaxis=dict(title="Bulk R [mOhm*cm²]"),
            width=line_width,
            height=line_height,
        )
        total_line_fig.update_layout(
            title=dict(text=total_name, x=0.5),
            xaxis=dict(title="pressure [bar]"),
            yaxis=dict(title="Total R [mOhm*cm²]"),
            showlegend=show_legend,
            width=line_width,
            height=line_height,
        )
        total_bar_fig.update_layout(
            title=dict(text=f"{total_name} @ {bar_pressure:g} bar", x=0.5),
            yaxis=dict(title="Total R [mOhm*cm²]"),
            xaxis=dict(title="measurement"),
            width=bar_width,
            height=bar_height,
        )
        for chart in (fig, bar_fig, total_line_fig, total_bar_fig, tpr_line_fig, tpr_bar_fig, needle_line_fig, needle_bar_fig, gdl_line_fig, gdl_bar_fig, measurement_components_fig, measurement_components_bar_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig):
            chart.update_layout(title_font=dict(size=16, color="black"))
            chart.update_xaxes(mirror="allticks", ticks="inside", ticklen=6, tickwidth=2, title_font=dict(size=16))
            chart.update_yaxes(mirror="allticks", ticks="inside", ticklen=6, tickwidth=2, title_font=dict(size=16))
        for chart in (bar_fig, total_bar_fig, tpr_bar_fig, needle_bar_fig, gdl_bar_fig):
            chart.update_xaxes(ticks="", mirror=True)
        if not show_titles:
            for chart in (fig, bar_fig, total_line_fig, total_bar_fig, tpr_line_fig, tpr_bar_fig, needle_line_fig, needle_bar_fig, gdl_line_fig, gdl_bar_fig, measurement_components_fig, measurement_components_bar_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig):
                chart.update_layout(title=None, margin=dict(t=20))
        if y_min is not None or y_max is not None:
            for chart in (fig, bar_fig, total_line_fig, total_bar_fig, tpr_line_fig, tpr_bar_fig, needle_line_fig, needle_bar_fig, gdl_line_fig, gdl_bar_fig, measurement_components_fig, measurement_components_bar_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig):
                chart.update_yaxes(range=y_range)
        if x_min is not None or x_max is not None:
            for chart in (fig, total_line_fig, tpr_line_fig, needle_line_fig, gdl_line_fig, measurement_components_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig):
                chart.update_xaxes(range=x_range)
        apply_resistance_axis_titles()
        return (
            controls, style_store, series_order_store, fig, bar_fig, pressure_options,
            needle_bar_fig, needle_line_fig, {"display": "flex" if use_needle else "none"},
            gdl_line_fig, gdl_bar_fig, total_line_fig, total_bar_fig,
            component_options, selected_component_key, measurement_components_fig, measurement_components_bar_fig,
            cycle_options, selected_cycle_key, cycle_icr_fig, current_cycle_options, selected_current_cycle, current_density_fig, cycle_tpr_fig,
            {"display": "flex" if use_needle else "none"}, message,
            f"{icr_name} @ {bar_pressure:g} bar",
            f"GDL Resistance @ {bar_pressure:g} bar",
            f"{total_name} @ {bar_pressure:g} bar",
            total_name,
            f"{icr_name} vs. Pressure",
            f"{icr_name} by cycle",
            f"{icr_name} by current",
            tpr_current_fig,
            {"display": "flex" if use_needle else "none"},
            tpr_line_fig,
            tpr_bar_fig,
            f"TPR @ {bar_pressure:g} bar",
        )

    fig.update_layout(
        title=dict(text=f"{icr_name} vs. Pressure", x=0.5),
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        yaxis=dict(title="ICR [mOhm*cm²]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="v", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    fig.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
    fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    bar_fig.update_layout(
        title=dict(text=f"{icr_name} @ {bar_pressure:g} bar", x=0.5),
        yaxis=dict(title="ICR [mOhm*cm²]", linecolor="black", mirror=True),
        xaxis=dict(title="measurement", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="h", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        barmode="group",
        bargap=bar_gap,
        width=bar_width,
        height=bar_height,
    )
    bar_fig.update_xaxes(showgrid=False)
    if bar_tickvals:
        bar_fig.update_xaxes(tickmode="array", tickvals=bar_tickvals, ticktext=bar_ticktext)
    bar_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    bar_fig.update_layout(
        title=dict(text=f"{icr_name} @ {bar_pressure:g} bar", x=0.5),
        yaxis=dict(title="ICR [mOhm*cm²]", linecolor="black", mirror=True),
        xaxis=dict(title="measurement", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="h", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        barmode="group",
        bargap=bar_gap,
        width=bar_width,
        height=bar_height,
    )
    bar_fig.update_xaxes(showgrid=False)
    if bar_tickvals:
        bar_fig.update_xaxes(tickmode="array", tickvals=bar_tickvals, ticktext=bar_ticktext)
        bar_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    needle_bar_fig.update_layout(
        title=dict(text="Bulk Resistance", x=0.5),
        yaxis=dict(title="Bulk R [mOhm*cm²]", linecolor="black", mirror=True),
        xaxis=dict(title="measurement", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="h", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        barmode="group",
        bargap=bar_gap,
        width=bar_width,
        height=bar_height,
    )
    needle_bar_fig.update_xaxes(showgrid=False)
    if bar_tickvals:
        needle_bar_fig.update_xaxes(tickmode="array", tickvals=bar_tickvals, ticktext=bar_ticktext)
    needle_bar_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    needle_line_fig.update_layout(
        title=dict(text="Bulk Resistance vs. Pressure", x=0.5),
        xaxis=dict(title="pressure [bar]", linecolor="black", mirror=True),
        yaxis=dict(title="Bulk R [mOhm*cm²]", linecolor="black", mirror=True),
        legend=dict(bordercolor="black", borderwidth=1, orientation="v", yanchor="top", y=legend_y, xanchor=legend_xanchor, x=legend_x),
        showlegend=show_legend,
        plot_bgcolor="white",
        width=line_width,
        height=line_height,
    )
    needle_line_fig.update_xaxes(showgrid=show_line_grid, gridcolor="#eee")
    needle_line_fig.update_yaxes(showgrid=show_line_grid, gridcolor="#eee")

    for chart in (fig, bar_fig, total_line_fig, total_bar_fig, tpr_line_fig, tpr_bar_fig, needle_line_fig, needle_bar_fig, gdl_line_fig, gdl_bar_fig, measurement_components_fig, measurement_components_bar_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig):
        chart.update_layout(title_font=dict(size=16, color="black"))
        chart.update_xaxes(mirror="allticks", ticks="inside", ticklen=6, tickwidth=2, title_font=dict(size=16))
        chart.update_yaxes(mirror="allticks", ticks="inside", ticklen=6, tickwidth=2, title_font=dict(size=16))
    for chart in (bar_fig, total_bar_fig, tpr_bar_fig, needle_bar_fig, gdl_bar_fig):
        chart.update_xaxes(ticks="", mirror=True)
    if not show_titles:
        for chart in (fig, bar_fig, total_line_fig, total_bar_fig, tpr_line_fig, tpr_bar_fig, needle_line_fig, needle_bar_fig, gdl_line_fig, gdl_bar_fig, measurement_components_fig, measurement_components_bar_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig):
            chart.update_layout(title=None, margin=dict(t=20))
    if y_min is not None or y_max is not None:
        for chart in (fig, bar_fig, total_line_fig, total_bar_fig, tpr_line_fig, tpr_bar_fig, needle_line_fig, needle_bar_fig, gdl_line_fig, gdl_bar_fig, measurement_components_fig, measurement_components_bar_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig):
            chart.update_yaxes(range=y_range)
    if x_min is not None or x_max is not None:
        for chart in (fig, total_line_fig, tpr_line_fig, needle_line_fig, gdl_line_fig, measurement_components_fig, cycle_icr_fig, current_density_fig, tpr_current_fig, cycle_tpr_fig):
            chart.update_xaxes(range=x_range)

    apply_resistance_axis_titles()
    message = " | ".join(errors) if errors else ""
    return (
        controls, style_store, series_order_store, fig, bar_fig, pressure_options,
        needle_bar_fig, needle_line_fig, {"display": "flex" if use_needle else "none"},
        gdl_line_fig, gdl_bar_fig, total_line_fig, total_bar_fig,
        component_options, selected_component_key, measurement_components_fig, measurement_components_bar_fig,
        cycle_options, selected_cycle_key, cycle_icr_fig, current_cycle_options, selected_current_cycle, current_density_fig, cycle_tpr_fig,
        {"display": "flex" if use_needle else "none"}, message,
        f"{icr_name} @ {bar_pressure:g} bar",
        f"GDL Resistance @ {bar_pressure:g} bar",
        f"{total_name} @ {bar_pressure:g} bar",
        total_name,
        f"{icr_name} vs. Pressure",
        f"{icr_name} by cycle",
        f"{icr_name} by current",
        tpr_current_fig,
        {"display": "flex" if use_needle else "none"},
        tpr_line_fig,
        tpr_bar_fig,
        f"TPR @ {bar_pressure:g} bar",
    )


# ------------------------------------------------------------------ projects
@callback(
    Output("icr_project_select", "options"),
    Output("icr_projects_folder", "children"),
    Input("icr_projects_refresh", "data"),
)
def refresh_project_list(_refresh):
    return project_options(), str(projects_dir())


def project_options() -> List[dict]:
    return [{"label": project_option_label(project), "value": project["file"]} for project in list_projects()]


@callback(
    Output("icr_project_message", "children"),
    Output("icr_project_select", "options", allow_duplicate=True),
    Output("icr_project_select", "value"),
    Input("icr_project_save", "n_clicks"),
    State("icr_project_name", "value"),
    *[State(store_id, "data") for store_id in PROJECT_STORES],
    *[State(setting_id, "value") for setting_id in PROJECT_SETTINGS],
    prevent_initial_call=True,
)
def save_project(n_clicks, name, *values):
    if not n_clicks:
        return no_update, no_update, no_update
    stores = dict(zip(PROJECT_STORES, values[: len(PROJECT_STORES)]))
    settings = dict(zip(PROJECT_SETTINGS, values[len(PROJECT_STORES):]))
    try:
        file_name, existed = write_project(name, stores, settings)
    except (OSError, ValueError, TypeError) as exc:
        return html.Div(f"Project not saved: {exc}", className="icr-msg-error"), no_update, no_update
    n_measurements = sum(len((group or {}).get("measurements") or {}) for group in (stores["icr_uploads_store"] or {}).values())
    verb = "Updated" if existed else "Saved"
    message = f"{verb} project '{str(name).strip()}' ({n_measurements} measurements) in {project_path(file_name)}."
    # Options and value in one response, so the new project is selectable at once.
    return html.Div(message, className="icr-msg-success"), project_options(), file_name


@callback(
    *[Output(store_id, "data", allow_duplicate=True) for store_id in PROJECT_STORES],
    *[Output(setting_id, "value", allow_duplicate=True) for setting_id in PROJECT_SETTINGS],
    Output("icr_project_pending", "data", allow_duplicate=True),
    Output("icr_order_refresh_store", "data", allow_duplicate=True),
    Output("icr_project_name", "value"),
    Output("icr_project_message", "children", allow_duplicate=True),
    Input("icr_project_load", "n_clicks"),
    State("icr_project_select", "value"),
    State("icr_order_refresh_store", "data"),
    prevent_initial_call=True,
)
def load_project(n_clicks, file_name, refresh):
    n_outputs = len(PROJECT_STORES) + len(PROJECT_SETTINGS) + 3

    def fail(text):
        return (*([no_update] * n_outputs), html.Div(text, className="icr-msg-error"))

    if not n_clicks:
        return (*([no_update] * n_outputs), no_update)
    if not file_name:
        return fail("Select a saved project first.")
    try:
        project = read_project(file_name)
    except FileNotFoundError:
        return fail("This project file no longer exists.")
    except (OSError, ValueError) as exc:
        return fail(f"Project could not be loaded: {exc}")

    stores = project.get("stores") or {}
    settings = project.get("settings") or {}
    store_values = [stores.get(store_id, no_update) for store_id in PROJECT_STORES]
    setting_values = [settings.get(setting_id, no_update) for setting_id in PROJECT_SETTINGS]
    # Values that the preset / default callbacks (triggered by this load) must keep.
    pending = {
        key: settings[key]
        for key in ("icr_fixed_tpr_enabled", "icr_legend_x", "icr_legend_y",
                    "icr_line_width", "icr_line_height", "icr_bar_width", "icr_bar_height")
        if key in settings
    }
    uploads = stores.get("icr_uploads_store") or {}
    n_measurements = sum(len((group or {}).get("measurements") or {}) for group in uploads.values())
    message = html.Div(
        f"Loaded project '{project.get('name')}' ({n_measurements} measurements, saved {format_saved_at(project.get('saved_at')) or 'unknown'}).",
        className="icr-msg-success",
    )
    return (
        *store_values,
        *setting_values,
        pending or None,
        int(refresh or 0) + 1,
        project.get("name") or no_update,
        message,
    )


@callback(
    Output("icr_project_delete_confirm", "displayed"),
    Output("icr_project_delete_confirm", "message"),
    Output("icr_project_message", "children", allow_duplicate=True),
    Input("icr_project_delete", "n_clicks"),
    State("icr_project_select", "value"),
    prevent_initial_call=True,
)
def confirm_delete_project(n_clicks, file_name):
    if not n_clicks:
        return no_update, no_update, no_update
    if not file_name:
        return False, no_update, html.Div("Select a saved project first.", className="icr-msg-error")
    return True, f"Delete the saved project '{file_name[: -len(PROJECT_SUFFIX)]}' from this computer? This cannot be undone.", no_update


@callback(
    Output("icr_project_message", "children", allow_duplicate=True),
    Output("icr_project_select", "options", allow_duplicate=True),
    Output("icr_project_select", "value", allow_duplicate=True),
    Input("icr_project_delete_confirm", "submit_n_clicks"),
    State("icr_project_select", "value"),
    prevent_initial_call=True,
)
def delete_project(submit_clicks, file_name):
    if not submit_clicks or not file_name:
        return no_update, no_update, no_update
    try:
        project_path(file_name).unlink()
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        return html.Div(f"Project not deleted: {exc}", className="icr-msg-error"), no_update, no_update
    return html.Div(f"Deleted project '{file_name[: -len(PROJECT_SUFFIX)]}'.", className="icr-hint"), project_options(), None
