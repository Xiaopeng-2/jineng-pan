# -*- coding: utf-8 -*-
"""
技能覆盖分析大屏 - 综合增强版 (jineng_latest.py)
=================================================
相对上一版的增强（只增不减）：
1. 【横轴完整显示】任务整体趋势默认展示全部技能项，配 Plotly 底部滑块可缩放平移，
   TopN 改为可选项（默认"全部"），不再截断
2. 【员工任务完成曲线】新增：X=时间点，每人完成率% / 完成项数两条曲线口径
3. 【个人改善分析】新增视图：任选员工+两个时间点，逐技能 Δ 条形图（红升绿降）、
   提升/下降明细表、完成率变化卡片
4. 【成长排行榜】新增视图：两个时间点之间全员总分变化排名
5. 【部门对比】新增视图：分组平均分曲线 + 分组×技能均分热力图
6. 【技能短板】新增视图：团队平均分最低的技能项排行
7. 【数据导出】新增视图：一键下载当前 Excel 和合并 CSV（utf-8-sig，Excel 打开不乱码）
8. 保留：人员排名 / 技能项分布 / 分数热力图 / 编辑数据 / 新增员工 / 新增技能 /
   删除工作表 / 新建时间点 / 总和自动修复 / Unicode 防乱码清洗
"""

import os
import re
import unicodedata
from datetime import datetime
from typing import Dict, List, Tuple

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# ==================== 页面基础配置 ====================
st.set_page_config(page_title="技能覆盖分析大屏", layout="wide", initial_sidebar_state="expanded")

PAGE_CSS = """
<style>
body, [data-testid="stAppViewContainer"]{
    background-color: #e6f7ff !important;
    color: #003366 !important;
}
[data-testid="stSidebar"]{ background-color: #d1e7f5 !important; }
div.stButton>button{
    background-color: #4cc9f0 !important; color: #000000 !important;
    border-radius:10px; height:40px; font-weight:700; margin:5px 0; width:100%;
}
div.stButton>button:hover{ background-color:#4895ef !important; color:#ffffff !important; }
.metric-card{
    background-color: #ffffff !important; padding:16px; border-radius:16px;
    text-align:center; box-shadow:0 0 15px rgba(0,0,0,0.08);
}
.metric-value{ font-size:32px; font-weight:800; color:#0066cc !important; }
.metric-label{ font-size:13px; color:#336699 !important; }
hr{ border:none; border-top:1px solid #bbd9f7; margin:16px 0; }
</style>
"""
st.markdown(PAGE_CSS, unsafe_allow_html=True)

DEFAULT_FILE_NAME = "jixiao.xlsx"
REQUIRED_COLS = ["明细", "员工", "自评值", "互评值", "分组", "时间点",
                 "自评值_数量总和", "互评值_数量总和"]

LINE_COLORS = [
    "#e63946", "#2a9d8f", "#4361ee", "#f4a261", "#9b5de5",
    "#00b4d8", "#ef476f", "#06d6a0", "#8d6a9f", "#ff7b00",
    "#3a86ff", "#8338ec", "#fb5607", "#06a77d", "#b56576",
]
COLOR_UP = "#e63946"    # 提升=红（国内习惯）
COLOR_DOWN = "#2a9d8f"  # 下降=绿


# ==================== 文本清洗（防乱码核心） ====================
def clean_text(value) -> str:
    """Unicode NFKC 规范化 + 去首尾空白 + 去不可见控制字符。"""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    s = unicodedata.normalize("NFKC", str(value))
    return "".join(ch for ch in s if ch.isprintable() or ch in "\t ").strip()


# ==================== 时间点排序 ====================
def sheet_sort_key(name: str):
    m = re.match(r"^\s*(\d{4})_(\d{1,2})\s*$", name)
    if m:
        return (int(m.group(1)), int(m.group(2)), 0)
    m = re.match(r"^\s*(\d{4})_[Qq]([1-4])\s*$", name)
    if m:
        return (int(m.group(1)), int(m.group(2)) * 3, 1)
    return (9999, 99, name)


# ==================== Excel 读写 ====================
def get_excel_writer(file_path: str) -> pd.ExcelWriter:
    return pd.ExcelWriter(file_path, engine="openpyxl")


def normalize_sheet_df(df0: pd.DataFrame, sheet_name: str) -> pd.DataFrame:
    df0 = df0.copy()
    df0.columns = [clean_text(c) for c in df0.columns]

    if not df0.empty and clean_text(df0.iloc[0, 0]) == "分组":  # 兼容旧宽表
        groups = [clean_text(g) for g in df0.iloc[0, 1:].tolist()]
        df0 = df0.drop(0).reset_index(drop=True)
        emp_cols = [c for c in df0.columns
                    if c not in ["明细", "自评值_数量总和", "互评值_数量总和", "编号"]]
        group_map = {emp: groups[i] if i < len(groups) and groups[i] else "默认分组"
                     for i, emp in enumerate(emp_cols)}
        df0 = df0.melt(id_vars=["明细"], value_vars=emp_cols,
                       var_name="员工", value_name="自评值")
        df0["分组"] = df0["员工"].map(group_map)
        df0["互评值"] = 0

    for col in ["明细", "员工", "分组"]:
        if col not in df0.columns:
            df0[col] = ""
    for col in ["自评值", "互评值"]:
        if col not in df0.columns:
            df0[col] = 0

    for col in ["明细", "员工", "分组"]:
        df0[col] = df0[col].map(clean_text)
    df0["分组"] = df0["分组"].replace("", "默认分组")

    for col in ["自评值", "互评值"]:
        df0[col] = pd.to_numeric(df0[col], errors="coerce").fillna(0)

    df0["时间点"] = sheet_name  # 强制与表名一致
    df0 = df0[(df0["明细"] != "") & (df0["员工"] != "") & (df0["明细"] != "分数总和")]
    return df0.reset_index(drop=True)


def calc_score_sum(df: pd.DataFrame, score_col: str) -> pd.DataFrame:
    sum_col = f"{score_col}_数量总和"
    if sum_col in df.columns:
        df = df.drop(columns=[sum_col])
    sum_df = (df.groupby("明细", as_index=False)[score_col].sum()
                .rename(columns={score_col: sum_col}))
    return df.merge(sum_df, on="明细", how="left")


def calc_all_sum(df: pd.DataFrame) -> pd.DataFrame:
    return calc_score_sum(calc_score_sum(df, "自评值"), "互评值")


def finalize_for_save(df: pd.DataFrame) -> pd.DataFrame:
    df = calc_all_sum(df)
    cols = [c for c in REQUIRED_COLS if c in df.columns]
    return df[cols + [c for c in df.columns if c not in cols]]


def save_all_sheets(file_path: str, frames: Dict[str, pd.DataFrame]):
    with get_excel_writer(file_path) as writer:
        for sn in sorted(frames.keys(), key=sheet_sort_key):
            finalize_for_save(frames[sn]).to_excel(writer, sheet_name=sn, index=False)
    st.cache_data.clear()


@st.cache_data(ttl=300, show_spinner="正在加载数据...")
def load_sheets(file_path: str) -> Tuple[List[str], Dict[str, pd.DataFrame]]:
    if not file_path or not os.path.exists(file_path):
        return [], {}
    try:
        xpd = pd.ExcelFile(file_path)
        frames: Dict[str, pd.DataFrame] = {}
        for s in xpd.sheet_names:
            try:
                df0 = pd.read_excel(xpd, sheet_name=s)
                if df0.empty:
                    continue
                frames[s] = normalize_sheet_df(df0.dropna(how="all"), s)
            except Exception as e:
                st.sidebar.warning(f"表 {s} 读取失败已跳过: {e}")
        return sorted(frames.keys(), key=sheet_sort_key), frames
    except Exception as e:
        st.sidebar.error(f"文件读取失败: {e}")
        return [], {}


def get_merged_df(frames, keys, groups) -> pd.DataFrame:
    dfs = []
    for k in keys:
        df0 = frames.get(k)
        if df0 is None:
            continue
        if groups:
            df0 = df0[df0["分组"].isin(groups)]
        dfs.append(df0)
    return pd.concat(dfs, axis=0, ignore_index=True) if dfs else pd.DataFrame()


def filter_groups(df0: pd.DataFrame, groups: List[str]) -> pd.DataFrame:
    return df0[df0["分组"].isin(groups)] if groups else df0


# ==================== 分析辅助函数 ====================
def emp_total(frames, t, groups, score_col) -> pd.Series:
    """某时间点各员工总分"""
    df0 = filter_groups(frames[t], groups)
    return df0.groupby("员工")[score_col].sum()


def emp_completion(frames, t, groups, score_col) -> pd.DataFrame:
    """某时间点各员工 完成项数/总项数/完成率%（得分>0 视为已完成）"""
    df0 = filter_groups(frames[t], groups)
    n_tasks = df0["明细"].nunique()
    done = df0[df0[score_col] > 0].groupby("员工")["明细"].nunique()
    res = pd.DataFrame({"完成项数": done})
    res["总项数"] = n_tasks
    res["完成率%"] = (res["完成项数"] / n_tasks * 100).round(1) if n_tasks else 0.0
    return res


def base_layout(fig: go.Figure, height: int = 560) -> go.Figure:
    fig.update_layout(
        template="plotly_white", height=height,
        font=dict(color="#003366"),
        legend=dict(orientation="h", y=-0.22),
        margin=dict(l=40, r=20, t=50, b=100),
        hovermode="x unified",
    )
    return fig


def two_time_picker(chosen_times, key_prefix, label1="基准时间点", label2="对比时间点"):
    c1, c2 = st.columns(2)
    t1 = c1.selectbox(label1, chosen_times, index=0, key=f"{key_prefix}_t1")
    t2 = c2.selectbox(label2, chosen_times,
                      index=len(chosen_times) - 1, key=f"{key_prefix}_t2")
    return t1, t2


# ==================== 页面主体 ====================
def main():
    # ---------- 侧边栏：文件配置 ----------
    st.sidebar.markdown("## 📁 数据文件配置")
    uploaded_file = st.sidebar.file_uploader("上传 jixiao.xlsx 文件", type="xlsx", key="file_upload")

    if uploaded_file is not None:
        SAVE_FILE = os.path.join(os.getcwd(), DEFAULT_FILE_NAME)
        with open(SAVE_FILE, "wb") as f:
            f.write(uploaded_file.getbuffer())
        st.sidebar.success(f"✅ 已上传并保存: {uploaded_file.name}")
    else:
        possible_paths = [
            os.path.join(os.getcwd(), DEFAULT_FILE_NAME),
            os.path.join("/tmp", DEFAULT_FILE_NAME),
            os.path.join("/mount/src", DEFAULT_FILE_NAME),
        ]
        SAVE_FILE = next((p for p in possible_paths if os.path.exists(p)), None)
        if SAVE_FILE is None:
            SAVE_FILE = os.path.join(os.getcwd(), DEFAULT_FILE_NAME)
            st.sidebar.warning("⚠️ 未找到默认文件，请上传 Excel 文件")

    sheets, sheet_frames = load_sheets(SAVE_FILE)

    # ---------- 自动修复总和列 ----------
    if sheet_frames:
        repaired = {sn: calc_all_sum(df0) for sn, df0 in sheet_frames.items()}
        if any(not df0.equals(repaired[sn]) for sn, df0 in sheet_frames.items()):
            try:
                save_all_sheets(SAVE_FILE, repaired)
                sheet_frames = repaired
                st.sidebar.info("🔧 已自动重算所有表的数量总和")
            except Exception as e:
                st.sidebar.warning(f"自动修复写回失败（只读继续）: {e}")

    # ---------- 侧边栏：新增时间点 ----------
    st.sidebar.markdown("---")
    st.sidebar.markdown("### ➕ 新增数据时间点")
    current_year = datetime.now().year
    year = st.sidebar.selectbox("选择年份", list(range(current_year - 2, current_year + 3)), index=2)
    mode = st.sidebar.radio("时间类型", ["月份", "季度"], horizontal=True)
    if mode == "月份":
        month = st.sidebar.selectbox("选择月份", list(range(1, 13)))
        new_sheet_name = f"{year}_{month:02d}"
    else:
        quarter = st.sidebar.selectbox("选择季度", ["Q1", "Q2", "Q3", "Q4"])
        new_sheet_name = f"{year}_{quarter}"

    if st.sidebar.button("创建新的时间点", use_container_width=True):
        if new_sheet_name in sheets:
            st.sidebar.error(f"❌ 时间点 {new_sheet_name} 已存在！")
        else:
            try:
                prev = [s for s in sheets if sheet_sort_key(s) < sheet_sort_key(new_sheet_name)]
                if prev:
                    base_df = sheet_frames[prev[-1]].copy()
                    st.sidebar.info(f"📋 继承上期数据: {prev[-1]}")
                else:
                    base_df = pd.DataFrame(columns=["明细", "员工", "自评值", "互评值", "分组"])
                    st.sidebar.info("📝 无上期数据，创建空白模板")
                sheet_frames[new_sheet_name] = normalize_sheet_df(base_df, new_sheet_name)
                save_all_sheets(SAVE_FILE, sheet_frames)
                sheets, sheet_frames = load_sheets(SAVE_FILE)
                st.sidebar.success(f"✅ 创建成功: {new_sheet_name}")
            except Exception as e:
                st.sidebar.error(f"❌ 创建失败: {e}")

    # ---------- 侧边栏：人员/技能管理 ----------
    if sheets:
        st.sidebar.markdown("---")
        st.sidebar.markdown("### 👥 人员 / 技能管理")
        target_sheet = st.sidebar.selectbox("目标工作表", sheets, index=len(sheets) - 1)
        tdf = sheet_frames[target_sheet]

        with st.sidebar.expander("➕ 新增员工（自动补齐全部技能行）", expanded=False):
            new_emp = st.text_input("员工姓名（支持中文/越南文）", key="new_emp")
            exist_groups = sorted(tdf["分组"].unique().tolist())
            grp_choice = st.selectbox("所属分组", exist_groups + ["＋新建分组"], key="new_emp_grp")
            new_grp = st.text_input("新分组名称", key="new_grp") if grp_choice == "＋新建分组" else grp_choice
            if st.button("确认新增员工", use_container_width=True):
                emp, grp = clean_text(new_emp), clean_text(new_grp) or "默认分组"
                if not emp:
                    st.error("❌ 姓名不能为空")
                elif emp in tdf["员工"].unique():
                    st.error(f"❌ 员工 {emp} 已存在于 {target_sheet}")
                else:
                    tasks = tdf["明细"].drop_duplicates().tolist()
                    add = pd.DataFrame({"明细": tasks, "员工": emp,
                                        "自评值": 0, "互评值": 0, "分组": grp})
                    sheet_frames[target_sheet] = normalize_sheet_df(
                        pd.concat([tdf, add], ignore_index=True), target_sheet)
                    save_all_sheets(SAVE_FILE, sheet_frames)
                    st.success(f"✅ 已新增 {emp}（{grp}），共 {len(tasks)} 行")
                    st.rerun()

        with st.sidebar.expander("➕ 新增技能项（自动补齐全部员工行）", expanded=False):
            new_task = st.text_input("技能项名称", key="new_task")
            if st.button("确认新增技能项", use_container_width=True):
                task = clean_text(new_task)
                if not task:
                    st.error("❌ 技能项不能为空")
                elif task in tdf["明细"].unique():
                    st.error("❌ 技能项已存在")
                else:
                    emps = tdf[["员工", "分组"]].drop_duplicates()
                    add = emps.assign(明细=task, 自评值=0, 互评值=0)
                    sheet_frames[target_sheet] = normalize_sheet_df(
                        pd.concat([tdf, add], ignore_index=True), target_sheet)
                    save_all_sheets(SAVE_FILE, sheet_frames)
                    st.success(f"✅ 已新增技能项「{task}」")
                    st.rerun()

        with st.sidebar.expander("🗑 删除时间工作表（不可恢复）", expanded=False):
            del_sheet = st.selectbox("选择要删除的工作表", sheets, key="del_sheet")
            confirm = st.checkbox(f"我确认删除 {del_sheet}", key="del_confirm")
            if st.button("确认删除", use_container_width=True, disabled=not confirm):
                sheet_frames.pop(del_sheet, None)
                if sheet_frames:
                    save_all_sheets(SAVE_FILE, sheet_frames)
                    st.success(f"✅ 已删除 {del_sheet}")
                    st.rerun()
                else:
                    st.error("❌ 至少保留一张工作表")

    # ---------- 侧边栏：筛选器 ----------
    st.sidebar.markdown("---")
    st.sidebar.markdown("### 🔍 数据筛选")
    time_choice = st.sidebar.multiselect(
        "选择月份/季度（按时间顺序展示）", sheets,
        default=sheets[-2:] if len(sheets) >= 2 else sheets)
    all_groups = sorted({g for df0 in sheet_frames.values() for g in df0["分组"].unique()})
    selected_groups = st.sidebar.multiselect("选择分组", all_groups, default=all_groups)
    score_dimension = st.sidebar.radio(
        "分数维度", ["自评分数", "互评分数", "双维度对比"], horizontal=True, index=0)
    score_col = "自评值" if score_dimension == "自评分数" else "互评值"

    view = st.sidebar.radio("切换视图", [
        "📈 趋势对比", "🌱 个人改善分析", "🏆 成长排行榜", "🏢 部门对比",
        "📊 人员排名", "📋 技能项分布", "🔥 分数热力图", "⚠️ 技能短板",
        "✏️ 编辑数据", "💾 数据导出",
    ])

    df = get_merged_df(sheet_frames, time_choice, selected_groups)

    # ---------- 页面主体 ----------
    st.title("📊 技能覆盖分析大屏")
    st.markdown("---")
    if df.empty:
        st.warning("⚠️ 当前无可用数据，请检查文件与筛选条件")
        return

    # KPI 卡片
    total_done = int((df[score_col] > 0).sum())
    total_cells = len(df)
    c1, c2, c3, c4, c5 = st.columns(5)
    for col, val, label in [
        (c1, df["员工"].nunique(), "参与人数"),
        (c2, df["明细"].nunique(), "技能项总数"),
        (c3, int(df["自评值"].sum()), "自评总分数"),
        (c4, int(df["互评值"].sum()), "互评总分数"),
        (c5, f"{total_done / total_cells * 100:.1f}%" if total_cells else "-", "整体完成率"),
    ]:
        col.markdown(f'<div class="metric-card"><div class="metric-value">{val}</div>'
                     f'<div class="metric-label">{label}</div></div>', unsafe_allow_html=True)
    st.markdown("---")

    chosen_times = sorted([t for t in time_choice if t in sheet_frames], key=sheet_sort_key)
    color_map = {t: LINE_COLORS[i % len(LINE_COLORS)] for i, t in enumerate(chosen_times)}

    # ==================== 视图：趋势对比（5 个曲线页签） ====================
    if view == "📈 趋势对比":
        st.subheader("📈 趋势对比")
        if not chosen_times:
            st.info("请先在左侧选择至少 1 个时间点")
            return

        tab1, tab2, tab3, tab4, tab5 = st.tabs([
            "👤 员工总分对比", "🧩 任务整体趋势", "📶 个人成长曲线",
            "✅ 员工任务完成曲线", "🏢 部门均分曲线"])

        with tab1:  # 员工总分对比：全员工完整显示
            emp_order = (df[["员工", "分组"]].drop_duplicates()
                         .sort_values(["分组", "员工"])["员工"].tolist())
            fig = go.Figure()
            for t in chosen_times:
                totals = emp_total(sheet_frames, t, selected_groups, score_col)
                y = [float(totals[e]) if e in totals.index else None for e in emp_order]
                fig.add_trace(go.Scatter(
                    x=emp_order, y=y, name=t, mode="lines+markers",
                    line=dict(color=color_map[t], width=3), marker=dict(size=8),
                    connectgaps=False))
            fig.update_xaxes(title="员工", tickangle=-35, rangeslider_visible=True)
            fig.update_yaxes(title="总分", rangemode="tozero")
            st.plotly_chart(base_layout(fig, 620), use_container_width=True)
            st.caption("💡 某时间点没有该员工时线条自动断开（表示当时未参与）；底部滑块可缩放。")

        with tab2:  # 任务整体趋势：默认全部技能 + 滑块缩放
            task_total = df.groupby("明细")[score_col].sum().sort_values(ascending=False)
            topn_opt = st.selectbox("显示范围", ["全部"] + [10, 15, 20, 30],
                                    index=0, key="task_topn")
            task_order = (task_total.index.tolist() if topn_opt == "全部"
                          else task_total.head(int(topn_opt)).index.tolist())
            fig = go.Figure()
            for t in chosen_times:
                tdf = filter_groups(sheet_frames[t], selected_groups)
                sums = tdf.groupby("明细")[score_col].sum()
                y = [float(sums[k]) if k in sums.index else None for k in task_order]
                fig.add_trace(go.Scatter(
                    x=task_order, y=y, name=t, mode="lines+markers",
                    line=dict(color=color_map[t], width=3), marker=dict(size=7),
                    connectgaps=False))
            fig.update_xaxes(title="技能项", tickangle=-45, rangeslider_visible=True)
            fig.update_yaxes(title="团队总分", rangemode="tozero")
            st.plotly_chart(base_layout(fig, 680), use_container_width=True)
            st.caption(f"💡 当前显示全部 {len(task_order)} 个技能项；拖底部滑块可局部放大。")

        with tab3:  # 个人成长曲线
            all_emps = sorted(df["员工"].unique().tolist())
            picked = st.multiselect("选择要对比的员工", all_emps,
                                    default=all_emps, key="growth_emps")
            if picked:
                fig = go.Figure()
                for i, emp in enumerate(picked):
                    y = []
                    for t in chosen_times:
                        sub = filter_groups(sheet_frames[t], selected_groups)
                        sub = sub[sub["员工"] == emp]
                        y.append(float(sub[score_col].sum()) if not sub.empty else None)
                    fig.add_trace(go.Scatter(
                        x=chosen_times, y=y, name=emp, mode="lines+markers",
                        line=dict(color=LINE_COLORS[i % len(LINE_COLORS)], width=3),
                        marker=dict(size=9), connectgaps=False))
                fig.update_xaxes(title="时间点", type="category")
                fig.update_yaxes(title="总分", rangemode="tozero")
                st.plotly_chart(base_layout(fig, 600), use_container_width=True)
            else:
                st.info("请选择至少 1 名员工")

        with tab4:  # 员工任务完成曲线（本次新增重点）
            metric = st.radio("口径", ["完成率%", "完成项数"], horizontal=True, key="done_metric")
            all_emps = sorted(df["员工"].unique().tolist())
            picked = st.multiselect("选择员工", all_emps,
                                    default=all_emps, key="done_emps")
            if picked:
                fig = go.Figure()
                for i, emp in enumerate(picked):
                    y = []
                    for t in chosen_times:
                        comp = emp_completion(sheet_frames, t, selected_groups, score_col)
                        y.append(float(comp.loc[emp, metric]) if emp in comp.index else None)
                    fig.add_trace(go.Scatter(
                        x=chosen_times, y=y, name=emp, mode="lines+markers",
                        line=dict(color=LINE_COLORS[i % len(LINE_COLORS)], width=3),
                        marker=dict(size=9), connectgaps=False))
                fig.update_xaxes(title="时间点", type="category")
                fig.update_yaxes(title=metric, rangemode="tozero")
                st.plotly_chart(base_layout(fig, 600), use_container_width=True)
                st.caption("💡 完成 = 该技能得分 > 0；完成率 = 完成项数 ÷ 当期技能总项数。")
            else:
                st.info("请选择至少 1 名员工")

        with tab5:  # 部门均分曲线
            fig = go.Figure()
            for i, g in enumerate(selected_groups):
                y = []
                for t in chosen_times:
                    tdf = sheet_frames[t]
                    sub = tdf[tdf["分组"] == g]
                    if sub.empty or sub["员工"].nunique() == 0:
                        y.append(None)
                    else:
                        y.append(round(sub[score_col].sum() / sub["员工"].nunique(), 1))
                fig.add_trace(go.Scatter(
                    x=chosen_times, y=y, name=g, mode="lines+markers",
                    line=dict(color=LINE_COLORS[i % len(LINE_COLORS)], width=3),
                    marker=dict(size=10), connectgaps=False))
            fig.update_xaxes(title="时间点", type="category")
            fig.update_yaxes(title="人均总分", rangemode="tozero")
            st.plotly_chart(base_layout(fig, 560), use_container_width=True)

    # ==================== 视图：个人改善分析 ====================
    elif view == "🌱 个人改善分析":
        st.subheader("🌱 个人技能改善分析")
        if len(chosen_times) < 2:
            st.info("请至少选择 2 个时间点进行对比")
            return
        all_emps = sorted(df["员工"].unique().tolist())
        emp = st.selectbox("选择员工", all_emps)
        t1, t2 = two_time_picker(chosen_times, "improve")

        s1 = filter_groups(sheet_frames[t1], selected_groups)
        s2 = filter_groups(sheet_frames[t2], selected_groups)
        p1 = s1[s1["员工"] == emp].set_index("明细")[score_col]
        p2 = s2[s2["员工"] == emp].set_index("明细")[score_col]
        all_tasks = sorted(set(p1.index) | set(p2.index))
        delta = pd.DataFrame({
            t1: [float(p1.get(k, 0)) for k in all_tasks],
            t2: [float(p2.get(k, 0)) for k in all_tasks],
        }, index=all_tasks)
        delta["变化"] = delta[t2] - delta[t1]

        up = delta[delta["变化"] > 0]
        down = delta[delta["变化"] < 0]
        comp1 = float((p1 > 0).sum() / max(len(all_tasks), 1) * 100)
        comp2 = float((p2 > 0).sum() / max(len(all_tasks), 1) * 100)

        c1, c2, c3, c4 = st.columns(4)
        for col, val, label in [
            (c1, len(up), "📈 提升技能项"),
            (c2, len(down), "📉 下降技能项"),
            (c3, f"{delta['变化'].sum():+.0f}", "总分净变化"),
            (c4, f"{comp1:.0f}% → {comp2:.0f}%", "完成率变化"),
        ]:
            col.markdown(f'<div class="metric-card"><div class="metric-value">{val}</div>'
                         f'<div class="metric-label">{label}</div></div>',
                         unsafe_allow_html=True)

        changed = delta[delta["变化"] != 0].sort_values("变化", ascending=True)
        if changed.empty:
            st.info("两个时间点之间没有分数变化")
        else:
            fig = go.Figure(go.Bar(
                y=changed.index.tolist(), x=changed["变化"].tolist(), orientation="h",
                marker_color=[COLOR_UP if v > 0 else COLOR_DOWN for v in changed["变化"]],
                text=[f"{v:+.0f}" for v in changed["变化"]], textposition="outside",
            ))
            fig.update_xaxes(title=f"分数变化（{t1} → {t2}）")
            fig.update_layout(template="plotly_white",
                              height=max(400, 36 * len(changed)),
                              font=dict(color="#003366"),
                              margin=dict(l=20, r=40, t=30, b=40))
            st.plotly_chart(fig, use_container_width=True)
            st.dataframe(delta.style.applymap(
                lambda v: f"color:{COLOR_UP};font-weight:700" if v > 0 else
                (f"color:{COLOR_DOWN};font-weight:700" if v < 0 else ""),
                subset=["变化"]), use_container_width=True, height=320)

    # ==================== 视图：成长排行榜 ====================
    elif view == "🏆 成长排行榜":
        st.subheader("🏆 全员成长排行榜")
        if len(chosen_times) < 2:
            st.info("请至少选择 2 个时间点进行对比")
            return
        t1, t2 = two_time_picker(chosen_times, "rank")
        tot1 = emp_total(sheet_frames, t1, selected_groups, score_col)
        tot2 = emp_total(sheet_frames, t2, selected_groups, score_col)
        all_emps = sorted(set(tot1.index) | set(tot2.index))
        rank = pd.DataFrame({
            t1: [float(tot1.get(e, 0)) for e in all_emps],
            t2: [float(tot2.get(e, 0)) for e in all_emps],
        }, index=all_emps)
        rank["成长值"] = rank[t2] - rank[t1]
        rank = rank.sort_values("成长值", ascending=False)

        fig = go.Figure(go.Bar(
            x=rank.index.tolist(), y=rank["成长值"].tolist(),
            marker_color=[COLOR_UP if v > 0 else (COLOR_DOWN if v < 0 else "#adb5bd")
                          for v in rank["成长值"]],
            text=[f"{v:+.0f}" for v in rank["成长值"]], textposition="outside",
        ))
        fig.update_xaxes(title="员工", tickangle=-30)
        fig.update_yaxes(title=f"总分变化（{t1} → {t2}）")
        st.plotly_chart(base_layout(fig, 540), use_container_width=True)
        st.dataframe(rank, use_container_width=True)

    # ==================== 视图：部门对比 ====================
    elif view == "🏢 部门对比":
        st.subheader("🏢 部门（分组）对比")
        sel_groups = selected_groups or all_groups

        st.markdown("**各分组 × 技能项 平均分热力图**（所选时间点汇总）")
        g_pivot = df.pivot_table(index="分组", columns="明细", values=score_col,
                                 aggfunc="mean", fill_value=0).round(2)
        if not g_pivot.empty:
            fig = go.Figure(data=go.Heatmap(
                z=g_pivot.values, x=g_pivot.columns.tolist(), y=g_pivot.index.tolist(),
                colorscale=[[0, "#e6f7ff"], [0.4, "#99c2ff"], [0.7, "#4cc9f0"], [1, "#0066cc"]],
                text=g_pivot.values, texttemplate="%{text}",
                hovertemplate="分组:%{y}<br>技能:%{x}<br>均分:%{z}<extra></extra>"))
            fig.update_xaxes(tickangle=-45)
            st.plotly_chart(base_layout(fig, 420), use_container_width=True)

        st.markdown("**各分组员工总分箱线图**（看组内离散度）")
        emp_tot = df.groupby(["分组", "员工"], as_index=False)[score_col].sum()
        fig = go.Figure()
        for i, g in enumerate(sel_groups):
            sub = emp_tot[emp_tot["分组"] == g]
            fig.add_trace(go.Box(y=sub[score_col], name=g,
                                 marker_color=LINE_COLORS[i % len(LINE_COLORS)],
                                 boxmean=True))
        fig.update_yaxes(title="员工总分", rangemode="tozero")
        st.plotly_chart(base_layout(fig, 500), use_container_width=True)

    # ==================== 视图：人员排名 ====================
    elif view == "📊 人员排名":
        st.subheader("📊 人员分数排名")
        fig = go.Figure()
        if score_dimension == "双维度对比":
            emp_stats = (df.groupby("员工")[["自评值", "互评值"]].sum().reset_index()
                         .sort_values("自评值", ascending=False))
            fig.add_trace(go.Bar(x=emp_stats["员工"], y=emp_stats["自评值"],
                                 name="自评", marker_color="#4cc9f0"))
            fig.add_trace(go.Bar(x=emp_stats["员工"], y=emp_stats["互评值"],
                                 name="互评", marker_color="#f72585"))
            fig.update_layout(barmode="group")
        else:
            emp_stats = (df.groupby("员工")[score_col].sum()
                         .sort_values(ascending=False).reset_index())
            fig.add_trace(go.Bar(x=emp_stats["员工"], y=emp_stats[score_col],
                                 name=score_dimension, marker_color="#4cc9f0",
                                 text=emp_stats[score_col], textposition="outside"))
        fig.update_xaxes(title="员工", tickangle=-30, rangeslider_visible=True)
        fig.update_yaxes(title="总分", rangemode="tozero")
        st.plotly_chart(base_layout(fig, 560), use_container_width=True)

    # ==================== 视图：技能项分布 ====================
    elif view == "📋 技能项分布":
        st.subheader("📋 各技能项分数分布（全部技能项）")
        agg_df = df.groupby(["明细", "员工"], as_index=False)[[score_col]].sum()
        task_order = (agg_df.groupby("明细")[score_col].sum()
                      .sort_values(ascending=False).index.tolist())
        fig = go.Figure()
        for i, emp in enumerate(sorted(agg_df["员工"].unique())):
            sub = agg_df[agg_df["员工"] == emp].set_index("明细").reindex(task_order)
            fig.add_trace(go.Bar(x=task_order, y=sub[score_col].fillna(0), name=emp,
                                 marker_color=LINE_COLORS[i % len(LINE_COLORS)]))
        fig.update_layout(barmode="stack")
        fig.update_xaxes(title="技能项", tickangle=-45, rangeslider_visible=True)
        fig.update_yaxes(title="分数", rangemode="tozero")
        st.plotly_chart(base_layout(fig, 680), use_container_width=True)

    # ==================== 视图：分数热力图 ====================
    elif view == "🔥 分数热力图":
        st.subheader("🔥 人员-技能项分数热力图")
        pivot_df = df.pivot_table(index="员工", columns="明细", values=score_col,
                                  aggfunc="sum", fill_value=0)
        if pivot_df.empty:
            st.info("暂无有效数据")
        else:
            fig = go.Figure(data=go.Heatmap(
                z=pivot_df.values, x=pivot_df.columns.tolist(), y=pivot_df.index.tolist(),
                colorscale=[[0, "#e6f7ff"], [0.4, "#99c2ff"], [0.7, "#4cc9f0"], [1, "#0066cc"]],
                text=pivot_df.values, texttemplate="%{text}",
                hovertemplate="员工:%{y}<br>技能:%{x}<br>分数:%{z}<extra></extra>"))
            fig.update_xaxes(tickangle=-45)
            st.plotly_chart(base_layout(fig, 720), use_container_width=True)

    # ==================== 视图：技能短板 ====================
    elif view == "⚠️ 技能短板":
        st.subheader("⚠️ 团队技能短板分析")
        n = st.slider("显示最薄弱的前 N 项", 5, 41, 15)
        task_avg = (df.groupby("明细")[score_col].mean()
                    .sort_values(ascending=True).head(n))
        fig = go.Figure(go.Bar(
            y=task_avg.index.tolist(), x=task_avg.values.round(2).tolist(),
            orientation="h", marker_color="#f4a261",
            text=task_avg.values.round(2), textposition="outside"))
        fig.update_xaxes(title="团队平均分（越低越薄弱）", rangemode="tozero")
        fig.update_layout(template="plotly_white", height=max(400, 40 * n),
                          font=dict(color="#003366"),
                          margin=dict(l=20, r=40, t=30, b=40))
        st.plotly_chart(fig, use_container_width=True)
        st.caption("💡 建议优先针对这些技能项组织培训。")

    # ==================== 视图：编辑数据 ====================
    elif view == "✏️ 编辑数据":
        st.subheader("✏️ 编辑数据")
        if len(chosen_times) != 1:
            st.info("编辑模式下请只选择 1 个时间点")
            return
        t = chosen_times[0]
        edited = st.data_editor(
            sheet_frames[t][["明细", "员工", "分组", "自评值", "互评值"]],
            num_rows="dynamic", use_container_width=True, height=560, key=f"editor_{t}")
        if st.button(f"💾 保存对 {t} 的修改", use_container_width=True):
            try:
                edited["自评值"] = pd.to_numeric(edited["自评值"], errors="coerce").fillna(0)
                edited["互评值"] = pd.to_numeric(edited["互评值"], errors="coerce").fillna(0)
                sheet_frames[t] = normalize_sheet_df(edited, t)
                save_all_sheets(SAVE_FILE, sheet_frames)
                st.success(f"✅ {t} 已保存（文本已自动清洗，不会乱码）")
                st.rerun()
            except Exception as e:
                st.error(f"❌ 保存失败: {e}")

    # ==================== 视图：数据导出 ====================
    elif view == "💾 数据导出":
        st.subheader("💾 数据导出")
        if os.path.exists(SAVE_FILE):
            with open(SAVE_FILE, "rb") as f:
                st.download_button("⬇️ 下载当前 Excel（jixiao.xlsx）", f.read(),
                                   file_name=DEFAULT_FILE_NAME,
                                   mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                   use_container_width=True)
        all_df = get_merged_df(sheet_frames, sheets, all_groups)
        if not all_df.empty:
            st.download_button(
                "⬇️ 下载合并明细 CSV（带 BOM，Excel 打开不乱码）",
                all_df.to_csv(index=False).encode("utf-8-sig"),
                file_name="jixiao_merged.csv", mime="text/csv",
                use_container_width=True)
        st.dataframe(all_df.head(200), use_container_width=True, height=420)


if __name__ == "__main__":
    main()
