
import re
import io
import time
import pandas as pd
import streamlit as st

# -----------------------------
# Page Config & Styles
# -----------------------------
st.set_page_config(
    page_title="AFS Task Generator",
    page_icon="🐝",
    layout="wide"
)

CUSTOM_CSS = """
<style>
.main > div { padding-top: 1rem; }
.badge { padding: 2px 8px; border-radius: 999px; font-size: 12px; display: inline-block; }
.badge-open-now { background: #DCFCE7; color: #065F46; }
.badge-test-small { background: #EDE9FE; color: #5B21B6; }
.badge-open { background: #E0F2FE; color: #075985; }
.badge-pause { background: #FEE2E2; color: #991B1B; }
.badge-ignore { background: #E5E7EB; color: #374151; }
.small { font-size: 12px; color: #6B7280; }
thead tr th { position: sticky; top: 0; background: #F8FAFC; }
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

# -----------------------------
# Helpers
# -----------------------------
def clean_colname(c: str) -> str:
    return (
        c.strip()
        .replace(" ", "_")
        .replace("/", "_per_")
        .replace("%", "pct")
        .replace("-", "_")
        .lower()
    )

def strip_excel_equals(s):
    if isinstance(s, str):
        m = re.match(r'=\s*"([^"]+)"\s*$', s)
        if m:
            return m.group(1)
    return s

def to_float(x):
    try:
        if x is None: return None
        return float(str(x).replace(",", "").strip())
    except Exception:
        return None

def normalize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    orig_cols = list(df.columns)
    df = df.copy()
    df.columns = [clean_colname(c) for c in df.columns]

    aliases = {
        "website_name": ["website_name", "website", "domain", "site"],
        "article_name": ["article_name", "original_article_name", "post_title", "article"],
        "post_id": ["post_id", "original_post_id", "postid", "post"],
        "ad_creative_id": ["ad_creative_id", "creative_id", "ad_creativeid", "adcreativeid", "creative"],
        "cost": ["cost", "spend"],
        "search_roi": ["search_roi", "revenue", "income"],
        "search_roipct": ["search_roi_pct", "search_roipct", "search_roi_pct".replace("%", "pct"), "search_roi%".replace("%", "pct")],
    }

    def pick(name: str) -> str:
        for cand in aliases[name]:
            if cand in df.columns:
                return cand
        raise KeyError(f"Missing required column for '{name}'. Found: {df.columns.tolist()}")

    col_site = pick("website_name")
    col_article = pick("article_name")
    col_post = pick("post_id")
    col_creative = pick("ad_creative_id")
    col_cost = pick("cost")
    col_roi = pick("search_roi")
    col_roipct = None
    for c in aliases["search_roipct"]:
        if c in df.columns:
            col_roipct = c
            break

    # Clean types
    df[col_post] = df[col_post].map(strip_excel_equals).astype(str)
    df[col_creative] = df[col_creative].map(strip_excel_equals).astype(str)
    df[col_site] = df[col_site].astype(str)
    df[col_article] = df[col_article].astype(str)
    df[col_cost] = df[col_cost].map(to_float)
    df[col_roi] = df[col_roi].map(to_float)
    if col_roipct:
        df[col_roipct] = df[col_roipct].map(to_float)

    # Rename
    rename_map = {
        col_site: "website_name",
        col_article: "article_name",
        col_post: "post_id",
        col_creative: "ad_creative_id",
        col_cost: "cost",
        col_roi: "search_roi",
    }
    if col_roipct:
        rename_map[col_roipct] = "search_roipct"
    df = df.rename(columns=rename_map)

    # Compute ROI% (multiplier) if missing
    if "search_roipct" not in df.columns or df["search_roipct"].isna().all():
        df["search_roipct"] = df.apply(
            lambda r: (r["search_roi"] / r["cost"]) if (r["cost"] and r["cost"] > 0 and r["search_roi"] is not None) else None,
            axis=1,
        )

    df["profitable"] = df["search_roi"] > df["cost"]
    return df

PRIORITY = {"OPEN NOW": 5, "TEST SMALL": 4, "OPEN": 3, "PAUSE": 2, "IGNORE": 1}

def make_decisions(df: pd.DataFrame, params: dict) -> pd.DataFrame:
    # Compute decision per row
    rows = []
    neg_sites = set([s.strip().lower() for s in params.get("pause_if_negative_domains", [])])
    for _, r in df.iterrows():
        roi = r.get("search_roi")
        cost = r.get("cost")
        roipct = r.get("search_roipct")
        site = str(r.get("website_name", "")).strip().lower()

        decision = "IGNORE"
        why = "Neutral / low-signal pair."

        if roi is None or cost is None or roipct is None:
            decision = "IGNORE"
            why = "Missing metrics; cannot decide."
        else:
            if site in neg_sites and roi < cost:
                decision, why = "PAUSE", "Loss-making pair on a negative domain."
            elif roi > cost and roipct >= params["open_now_min_roipct"] and params["open_now_min_cost"] <= cost <= params["open_now_max_cost"]:
                decision, why = "OPEN NOW", "Strong ROI with moderate spend; scale now."
            elif roi > cost and roipct >= params["test_small_min_roipct"] and cost < params["test_small_max_cost"]:
                decision, why = "TEST SMALL", "Very high ROI on tiny spend; validate."
            elif roi > cost and params["open_min_roipct"] <= roipct < params["open_max_roipct"] and params["open_min_cost"] <= cost <= params["open_max_cost"]:
                decision, why = "OPEN", "Profitable with good ROI%; open and monitor."
            elif roi < cost:
                decision, why = "PAUSE", "Unprofitable; pause unless a fix is planned."

        drow = dict(r)
        drow["decision"] = decision
        drow["rationale"] = why
        rows.append(drow)

    out = pd.DataFrame(rows)

    # Deduplicate: keep highest-priority per (site, post, creative)
    out["__key"] = out["website_name"].astype(str) + "|" + out["post_id"].astype(str) + "|" + out["ad_creative_id"].astype(str)
    out["__prio"] = out["decision"].map(PRIORITY)
    out = out.sort_values(["__key", "__prio", "search_roipct"], ascending=[True, False, False])
    out = out.drop_duplicates(subset="__key", keep="first").drop(columns=["__key", "__prio"])

    # Sort by decision priority and ROI%
    out["__order"] = out["decision"].map(lambda x: {"OPEN NOW":0, "TEST SMALL":1, "OPEN":2, "PAUSE":3, "IGNORE":4}.get(x, 9))
    out = out.sort_values(["__order", "search_roipct"], ascending=[True, False]).drop(columns="__order")
    return out

def style_decision(d):
    cls = {
        "OPEN NOW": "badge badge-open-now",
        "TEST SMALL": "badge badge-test-small",
        "OPEN": "badge badge-open",
        "PAUSE": "badge badge-pause",
        "IGNORE": "badge badge-ignore",
    }.get(d, "badge badge-ignore")
    return f'<span class="{cls}">{d}</span>'

def money_or_blank(x):
    try:
        return f"${float(x):,.2f}"
    except Exception:
        return ""

def mult_or_blank(x):
    try:
        return f"{float(x):.2f}x"
    except Exception:
        return ""

# -----------------------------
# Sidebar (Tier Key)
# -----------------------------
with st.sidebar:
    st.markdown("### 📑 Tier Key")
    st.markdown("**Post & Creative Tier Legend:**")
    st.markdown("- 🟢 **High ROI:** $51+")
    st.markdown("- 🟡 **Medium ROI:** $21–50")
    st.markdown("- 🔴 **Low ROI:** $5–20")
    st.caption("You can change thresholds in the panel below.")

# -----------------------------
# Header
# -----------------------------
st.title("RSOC Task Generator (AFS)")
st.caption("Upload a CSV file and select a task type to generate assignment suggestions.")

# -----------------------------
# Upload
# -----------------------------
uploaded = st.file_uploader("Upload your CSV file", type=["csv"], accept_multiple_files=False, help="Limit 200MB per file • CSV")

# -----------------------------
# Task Type
# -----------------------------
task_type = st.selectbox("Select Task Type", options=[
    "Decide: OPEN / TEST SMALL / OPEN NOW / PAUSE",
    "List: High ROI (Open Now)",
    "List: Medium ROI (Open)",
    "List: Low ROI (Test Small on tiny spend)",
])

# -----------------------------
# Decision Parameters
# -----------------------------
with st.expander("⚙️ Decision Settings", expanded=False):
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        open_now_min_roipct = st.number_input("OPEN NOW ≥ ROI×", value=1.30, step=0.05, min_value=1.0)
        open_min_roipct = st.number_input("OPEN ≥ ROI×", value=1.10, step=0.05, min_value=1.0)
        test_small_min_roipct = st.number_input("TEST SMALL ≥ ROI×", value=1.60, step=0.05, min_value=1.0)
    with c2:
        open_now_min_cost = st.number_input("OPEN NOW Min Cost", value=10.0, step=1.0, min_value=0.0)
        open_min_cost = st.number_input("OPEN Min Cost", value=20.0, step=1.0, min_value=0.0)
        test_small_max_cost = st.number_input("TEST SMALL Max Cost", value=10.0, step=1.0, min_value=0.0)
    with c3:
        open_now_max_cost = st.number_input("OPEN NOW Max Cost", value=200.0, step=5.0, min_value=0.0)
        open_max_cost = st.number_input("OPEN Max Cost", value=150.0, step=5.0, min_value=0.0)
    with c4:
        pause_if_negative_domains = st.text_input("Pause if domain in (comma-separated)", value="shrinkplus,theecofeed,flamingoof,wackojaco")

params = {
    "open_now_min_roipct": open_now_min_roipct,
    "open_now_min_cost": open_now_min_cost,
    "open_now_max_cost": open_now_max_cost,
    "open_min_roipct": open_min_roipct,
    "open_max_roipct": open_max_roipct,
    "open_min_cost": open_min_cost,
    "open_max_cost": open_max_cost,
    "test_small_min_roipct": test_small_min_roipct,
    "test_small_max_cost": test_small_max_cost,
    "pause_if_negative_domains": [s.strip().lower() for s in pause_if_negative_domains.split(",") if s.strip()],
}

# -----------------------------
# Output Pane
# -----------------------------
placeholder = st.empty()

if uploaded is None:
    st.info("👆 Please upload a CSV to continue.")
else:
    try:
        df = pd.read_csv(uploaded)
    except Exception:
        uploaded.seek(0)
        df = pd.read_csv(uploaded, sep=";")

    with st.spinner("Parsing and analyzing…"):
        ndf = normalize_dataframe(df)
        out = make_decisions(ndf, params)

    st.success(f"Analyzed {len(ndf):,} rows → produced {len(out):,} recommendations.")

    # KPI bar
    k1, k2, k3, k4, k5 = st.columns(5)
    counts = {
        "OPEN NOW": (out["decision"] == "OPEN NOW").sum(),
        "TEST SMALL": (out["decision"] == "TEST SMALL").sum(),
        "OPEN": (out["decision"] == "OPEN").sum(),
        "PAUSE": (out["decision"] == "PAUSE").sum(),
        "IGNORE": (out["decision"] == "IGNORE").sum(),
    }
    k1.metric("OPEN NOW", counts["OPEN NOW"])
    k2.metric("TEST SMALL", counts["TEST SMALL"])
    k3.metric("OPEN", counts["OPEN"])
    k4.metric("PAUSE", counts["PAUSE"])
    k5.metric("IGNORE", counts["IGNORE"])

    # Filter by task type
    if task_type == "Decide: OPEN / TEST SMALL / OPEN NOW / PAUSE":
        view = out.copy()
    elif task_type == "List: High ROI (Open Now)":
        view = out[out["decision"] == "OPEN NOW"].copy()
    elif task_type == "List: Medium ROI (Open)":
        view = out[out["decision"] == "OPEN"].copy()
    else:
        # Low ROI (Test Small on tiny spend)
        view = out[out["decision"] == "TEST SMALL"].copy()

    # Pretty columns
    view["ROI% (×)"] = view["search_roipct"].map(mult_or_blank)
    view["Cost"] = view["cost"].map(money_or_blank)
    view["ROI ($)"] = view["search_roi"].map(money_or_blank)
    view["Decision"] = view["decision"].map(style_decision)

    show_cols = ["website_name", "post_id", "ad_creative_id", "article_name", "Cost", "ROI ($)", "ROI% (×)", "Decision", "rationale"]

    st.markdown("#### Recommendations")
    st.caption("Grouped by decision; sortable and downloadable.")
    st.write(view[show_cols].to_html(escape=False, index=False), unsafe_allow_html=True)

    # Download buttons
    csv_bytes = out.to_csv(index=False).encode("utf-8")
    st.download_button("⬇️ Download Full Decisions (CSV)", data=csv_bytes, file_name="afs_decisions.csv", mime="text/csv")

