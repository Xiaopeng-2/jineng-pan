# -*- coding: utf-8 -*-
"""
技能覆盖分析大屏 - 优化版 (jineng_latest.py)
=================================================
相对 jineng0602.py 的主要优化：
1. 【曲线对比修复】新增「趋势对比」视图：
   - 员工总分对比 / 任务整体趋势 / 个人成长曲线 三张折线图
   - 时间点严格按 年_月 / 年_Qn 时间顺序排序（不再按字符串乱序）
   - 某时间点没有该员工时断开连线（不再强行连到 0 造成乱线）
   - X 轴标签旋转 + TopN 过滤，解决标签拥挤重叠
2. 【部门新增人员乱码修复】
   - 所有文本统一做 Unicode NFKC 规范化 + 去除不可见控制字符
   - 侧边栏提供「新增员工 / 新增技能项」功能，程序内写入（openpyxl UTF-8），
     避免手工改 Excel 造成的编码/格式错乱
   - 自动修复「时间点」列与工作表名不一致的历史数据
3. 【数据健壮性】总和列自动重算、空值兜底、缺列自动补 0
4. 【依赖精简】移除 streamlit-echarts / autorefresh / psutil，仅保留 plotly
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
[data-testid="stSidebar"]{
    background-color: #d1e7f5 !important;
}
div.stButton>button{
    background-color: #4cc9f0 !important;
    color: #000000 !important;
    border-radius:10px;
    height:40px;
    font-weight:700;
    margin:5px 0;
    width:100%;
}
div.stButton>button:hover{
    background-color:#4895ef !important;
    color:#ffffff !important;
}
.metric-card{
    background-color: #ffffff !important;
    padding:20px;
    border-radius:16px;
    text-align:center;
    box-shadow:0 0 15px rgba(0,0,0,0.08);
}
.metric-value{ font-size:36px; font-weight:800; color:#0066cc !important; }
.metric-label{ font-size:14px; color:#336699 !important; }
hr{ border:none; border-top:1px solid #bbd9f7; margin:16px 0; }
</style>
"""
st.markdown(PAGE_CSS, unsafe_allow_html=True)

DEFAULT_FILE_NAME = "jixiao.xlsx"
REQUIRED_COLS = ["明细", "员工", "自评值", "互评值", "分组", "时间点",
                 "自评值_数量总和", "互评值_数量总和"]

# 折线图配色池（区分度高，按时间点顺序循环取色，颜色稳定不随机）
LINE_COLORS = [
    "#e63946", "#2a9d8f", "#4361ee", "#f4a261", "#9b5de5",
    "#00b4d8", "#ef476f", "#06d6a0", "#8d6a9f", "#ff7b00",
    "#3a86ff", "#8338ec", "#fb5607", "#06ffa5", "#b56576",
]


# ==================== 文本清洗（防乱码核心） ====================
def clean_text(value) -> str:
    """统一清洗文本：Unicode NFKC 规范化 + 去首尾空白 + 去不可见控制字符。

    手工在 Excel/WPS/手机端录入中文名时常带入全角字符、零宽空格、
    BOM 等不可见字符，导致同一个人被识别成两个、图表标签乱码。
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    s = str(value)
    s = unicodedata.normalize("NFKC", s)
    s = "".join(ch for ch in s if ch.isprintable() or ch in "\t ")
    return s.strip()


# ==================== 时间点排序 ====================
def sheet_sort_key(name: str):
    """把 2025_09 / 2026_Q1 之类的工作表名解析为可比较的时间元组。"""
    m = re.match(r"^\s*(\d{4})_(\d{1,2})\s*$", name)
    if m:
        return (int(m.group(1)), int(m.group(2)), 0)
    m = re.match(r"^\s*(\d{4})_[Qq]([1-4])\s*$", name)
    if m:
        return (int(m.group(1)), int(m.group(2)) * 3, 1)
    return (9999, 99, name)


# ==================== Excel 读写工具 ====================
def get_excel_writer(file_path: str) -> pd.ExcelWriter:
    return pd.ExcelWriter(file_path, engine="openpyxl")


def normalize_sheet_df(df0: pd.DataFrame, sheet_name: str) -> pd.DataFrame:
    """把任意一张工作表规范化为标准长表，全部文本走 clean_text 防乱码。"""
    df0 = df0.copy()
    df0.columns = [clean_text(c) for c in df0.columns]

    # 兼容旧的「分组表头」宽表格式
    if not df0.empty and clean_text(df0.iloc[0, 0]) == "分组":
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

    # 补缺失列
    for col in ["明细", "员工", "分组"]:
        if col not in df0.columns:
            df0[col] = ""
    for col in ["自评值", "互评值"]:
        if col not in df0.columns:
            df0[col] = 0

    # 文本清洗
    for col in ["明细", "员工", "分组"]:
        df0[col] = df0[col].map(clean_text)
    df0["分组"] = df0["分组"].replace("", "默认分组")

    # 数值列
    for col in ["自评值", "互评值"]:
        df0[col] = pd.to_numeric(df0[col], errors="coerce").fillna(0)

    # 时间点列强制与工作表名一致（修复 2026_03 表内写成 2025_03 这类历史错误）
    df0["时间点"] = sheet_name

    # 剔除无效行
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
    df = calc_score_sum(df, "自评值")
    df = calc_score_sum(df, "互评值")
    return df


def finalize_for_save(df: pd.DataFrame) -> pd.DataFrame:
    """保存前整理列顺序并重算总和列。"""
    df = calc_all_sum(df)
    cols = [c for c in REQUIRED_COLS if c in df.columns]
    extra = [c for c in df.columns if c not in cols]
    return df[cols + extra]


def save_all_sheets(file_path: str, frames: Dict[str, pd.DataFrame]):
    with get_excel_writer(file_path) as writer:
        for sn in sorted(frames.keys(), key=sheet_sort_key):
            finalize_for_save(frames[sn]).to_excel(writer, sheet_name=sn, index=False)
    st.cache_data.clear()


# ==================== 数据加载 ====================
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
                df0 = df0.dropna(how="all")
                frames[s] = normalize_sheet_df(df0, s)
            except Exception as e:
                st.sidebar.warning(f"表 {s} 读取失败已跳过: {e}")
        return sorted(frames.keys(), key=sheet_sort_key), frames
    except Exception as e:
        st.sidebar.error(f"文件读取失败: {e}")
        return [], {}


def get_merged_df(frames: Dict[str, pd.DataFrame], keys: List[str],
                  groups: List[str]) -> pd.DataFrame:
    dfs = []
    for k in keys:
        df0 = frames.get(k)
        if df0 is None:
            continue
        if groups:
            df0 = df0[df0["分组"].isin(groups)]
        dfs.append(df0)
    if not dfs:
        return pd.DataFrame()
    return pd.concat(dfs, axis=0, ignore_index=True)


# ==================== 图表公共样式 ====================
def base_layout(fig: go.Figure, height: int = 520) -> go.Figure:
    fig.update_layout(
        template="plotly_white",
        height=height,
        font=dict(color="#003366"),
        legend=dict(orientation="h", y=-0.25),
        margin=dict(l=40, r=20, t=50, b=80),
        hovermode="x unified",
    )
    return fig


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

    # ---------- 自动修复：总和列 ----------
    if sheet_frames:
        repaired = {sn: calc_all_sum(df0) for sn, df0 in sheet_frames.items()}
        need_fix = any(not df0.equals(repaired[sn]) for sn, df0 in sheet_frames.items())
        if need_fix:
            try:
                save_all_sheets(SAVE_FILE, {sn: repaired[sn] for sn in sheet_frames})
                sheet_frames = repaired
                st.sidebar.info("🔧 已自动重算所有表的数量总和")
            except Exception as e:
                st.sidebar.warning(f"自动修复写回失败（只读模式继续）: {e}")

    # ---------- 侧边栏：新增时间点 ----------
    st.sidebar.markdown("---")
    st.sidebar.markdown("### ➕ 新增数据时间点")
    current_year = datetime.now().year
    year = st.sidebar.selectbox("选择年份", list(range(current_year - 2, current_year + 3)),
                                index=2)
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
                    base_df["时间点"] = new_sheet_name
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

    # ---------- 侧边栏：人员 / 技能管理（防乱码核心入口） ----------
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
                emp = clean_text(new_emp)
                grp = clean_text(new_grp) or "默认分组"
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
                    st.success(f"✅ 已在 {target_sheet} 新增 {emp}（{grp}），共 {len(tasks)} 行")
                    st.rerun()

        with st.sidebar.expander("➕ 新增技能项（自动补齐全部员工行）", expanded=False):
            new_task = st.text_input("技能项名称", key="new_task")
            if st.button("确认新增技能项", use_container_width=True):
                task = clean_text(new_task)
                if not task:
                    st.error("❌ 技能项不能为空")
                elif task in tdf["明细"].unique():
                    st.error(f"❌ 技能项已存在于 {target_sheet}")
                else:
                    emps = tdf[["员工", "分组"]].drop_duplicates()
                    add = emps.assign(明细=task, 自评值=0, 互评值=0)
                    sheet_frames[target_sheet] = normalize_sheet_df(
                        pd.concat([tdf, add], ignore_index=True), target_sheet)
                    save_all_sheets(SAVE_FILE, sheet_frames)
                    st.success(f"✅ 已在 {target_sheet} 新增技能项「{task}」")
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

    view = st.sidebar.radio(
        "切换视图",
        ["趋势对比", "人员排名", "技能项分布", "分数热力图", "编辑数据"])

    df = get_merged_df(sheet_frames, time_choice, selected_groups)

    # ---------- 页面主体 ----------
    st.title("📊 技能覆盖分析大屏")
    st.markdown("---")

    if df.empty:
        st.warning("⚠️ 当前无可用数据，请检查文件与筛选条件")
        return

    # 指标卡片
    c1, c2, c3, c4 = st.columns(4)
    for col, val, label in [
        (c1, df["员工"].nunique(), "参与人数"),
        (c2, df["明细"].nunique(), "技能项总数"),
        (c3, int(df["自评值"].sum()), "自评总分数"),
        (c4, int(df["互评值"].sum()), "互评总分数"),
    ]:
        col.markdown(f'<div class="metric-card"><div class="metric-value">{val}</div>'
                     f'<div class="metric-label">{label}</div></div>', unsafe_allow_html=True)
    st.markdown("---")

    chosen_times = sorted([t for t in time_choice if t in sheet_frames], key=sheet_sort_key)

    # ==================== 视图 1：趋势对比（曲线对比修复核心） ====================
    if view == "趋势对比":
        st.subheader("📈 趋势对比（曲线对比）")
        if len(chosen_times) < 1:
            st.info("请先在左侧选择至少 1 个时间点")
            return

        sub = st.radio("对比口径", ["员工总分对比", "任务整体趋势", "个人成长曲线"],
                       horizontal=True)

        # 每个时间点固定颜色（按时间顺序取色，不随机）
        color_map = {t: LINE_COLORS[i % len(LINE_COLORS)] for i, t in enumerate(chosen_times)}

        if sub == "员工总分对比":
            # X=员工，一条线=一个时间点；员工按 分组+姓名 排序；缺席的时间点断开
            emp_order = (df[["员工", "分组"]].drop_duplicates()
                         .sort_values(["分组", "员工"])["员工"].tolist())
            fig = go.Figure()
            for t in chosen_times:
                tdf = sheet_frames[t]
                if selected_groups:
                    tdf = tdf[tdf["分组"].isin(selected_groups)]
                totals = tdf.groupby("员工")[score_col].sum()
                y = [float(totals.get(e)) if e in totals.index else None for e in emp_order]
                fig.add_trace(go.Scatter(
                    x=emp_order, y=y, name=t, mode="lines+markers",
                    line=dict(color=color_map[t], width=3),
                    marker=dict(size=8),
                    connectgaps=False,  # 关键修复：缺席员工断线，不再画出误导性乱线
                ))
            fig.update_xaxes(title="员工", tickangle=-30)
            fig.update_yaxes(title="总分", rangemode="tozero")
            st.plotly_chart(base_layout(fig, 560), use_container_width=True)
            st.caption("💡 某时间点没有该员工时线条自动断开（表示当时未入职/未参与），不再强行连线。")

        elif sub == "任务整体趋势":
            # X=技能项，一条线=一个时间点
            topn = st.slider("展示总分最高的前 N 个技能项", 5, 60, 25)
            task_total = df.groupby("明细")[score_col].sum().sort_values(ascending=False)
            task_order = task_total.head(topn).index.tolist()
            fig = go.Figure()
            for t in chosen_times:
                tdf = sheet_frames[t]
                if selected_groups:
                    tdf = tdf[tdf["分组"].isin(selected_groups)]
                sums = tdf.groupby("明细")[score_col].sum()
                y = [float(sums.get(k)) if k in sums.index else None for k in task_order]
                fig.add_trace(go.Scatter(
                    x=task_order, y=y, name=t, mode="lines+markers",
                    line=dict(color=color_map[t], width=3),
                    marker=dict(size=7), connectgaps=False,
                ))
            fig.update_xaxes(title="技能项", tickangle=-45)
            fig.update_yaxes(title="团队总分", rangemode="tozero")
            st.plotly_chart(base_layout(fig, 620), use_container_width=True)

        else:  # 个人成长曲线
            # X=时间点（时间顺序），一条线=一个员工 —— 真正的纵向成长对比
            all_emps = sorted(df["员工"].unique().tolist())
            picked = st.multiselect("选择要对比的员工", all_emps, default=all_emps[:6])
            if not picked:
                st.info("请选择至少 1 名员工")
                return
            fig = go.Figure()
            for i, emp in enumerate(picked):
                y = []
                for t in chosen_times:
                    tdf = sheet_frames[t]
                    sub_df = tdf[tdf["员工"] == emp]
                    y.append(float(sub_df[score_col].sum()) if not sub_df.empty else None)
                fig.add_trace(go.Scatter(
                    x=chosen_times, y=y, name=emp, mode="lines+markers",
                    line=dict(color=LINE_COLORS[i % len(LINE_COLORS)], width=3),
                    marker=dict(size=9), connectgaps=False,
                ))
            fig.update_xaxes(title="时间点", type="category")
            fig.update_yaxes(title="总分", rangemode="tozero")
            st.plotly_chart(base_layout(fig, 560), use_container_width=True)

    # ==================== 视图 2：人员排名 ====================
    elif view == "人员排名":
        st.subheader("📈 人员分数排名")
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
        fig.update_xaxes(title="员工", tickangle=-30)
        fig.update_yaxes(title="总分", rangemode="tozero")
        st.plotly_chart(base_layout(fig, 520), use_container_width=True)

    # ==================== 视图 3：技能项分布 ====================
    elif view == "技能项分布":
        st.subheader("📋 各技能项分数分布")
        agg_df = df.groupby(["明细", "员工"], as_index=False)[[score_col]].sum()
        task_order = (agg_df.groupby("明细")[score_col].sum()
                      .sort_values(ascending=False).index.tolist())
        fig = go.Figure()
        for i, emp in enumerate(sorted(agg_df["员工"].unique())):
            sub = agg_df[agg_df["员工"] == emp].set_index("明细").reindex(task_order)
            fig.add_trace(go.Bar(
                x=task_order, y=sub[score_col].fillna(0), name=emp,
                marker_color=LINE_COLORS[i % len(LINE_COLORS)],
            ))
        fig.update_layout(barmode="stack")
        fig.update_xaxes(title="技能项", tickangle=-45)
        fig.update_yaxes(title="分数", rangemode="tozero")
        st.plotly_chart(base_layout(fig, 640), use_container_width=True)

    # ==================== 视图 4：分数热力图 ====================
    elif view == "分数热力图":
        st.subheader("🔥 人员-技能项分数热力图")
        pivot_df = df.pivot_table(index="员工", columns="明细", values=score_col,
                                  aggfunc="sum", fill_value=0)
        if pivot_df.empty:
            st.info("暂无有效数据")
        else:
            fig = go.Figure(data=go.Heatmap(
                z=pivot_df.values,
                x=pivot_df.columns.tolist(),
                y=pivot_df.index.tolist(),
                colorscale=[[0, "#e6f7ff"], [0.4, "#99c2ff"],
                            [0.7, "#4cc9f0"], [1, "#0066cc"]],
                text=pivot_df.values, texttemplate="%{text}",
                hovertemplate="员工:%{y}<br>技能:%{x}<br>分数:%{z}<extra></extra>",
            ))
            fig.update_xaxes(tickangle=-45)
            st.plotly_chart(base_layout(fig, 700), use_container_width=True)

    # ==================== 视图 5：编辑数据 ====================
    elif view == "编辑数据":
        st.subheader("✏️ 编辑数据")
        if len(chosen_times) != 1:
            st.info("编辑模式下请只选择 1 个时间点")
            return
        t = chosen_times[0]
        edit_df = sheet_frames[t].copy()
        edited = st.data_editor(
            edit_df[["明细", "员工", "分组", "自评值", "互评值"]],
            num_rows="dynamic", use_container_width=True, height=560,
            key=f"editor_{t}",
        )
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


if __name__ == "__main__":
    main()
