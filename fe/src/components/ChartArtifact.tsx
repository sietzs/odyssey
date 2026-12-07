"use client";

import { useEffect, useRef, useState } from "react";
import type { EChartsOption, EChartsType } from "echarts";
import { client, type Artifact } from "@/lib/api";

type ChartKind = "line" | "area" | "bar" | "horizontal_bar" | "stacked_bar" | "pie" | "doughnut" | "radar";
type ChartSpec = {
  version: 1;
  kind: ChartKind;
  title: string;
  labels: string[];
  series: { name: string; values: number[] }[];
};

const palette = ["#f0d79e", "#79cbe0", "#6fc99d", "#ef8f88", "#a990d8", "#e6a86f", "#7ed7c4", "#d9a6cc"];
const chartKinds = new Set<ChartKind>(["line", "area", "bar", "horizontal_bar", "stacked_bar", "pie", "doughnut", "radar"]);

function isChartSpec(value: unknown): value is ChartSpec {
  if (!value || typeof value !== "object") return false;
  const spec = value as Partial<ChartSpec>;
  return spec.version === 1
    && typeof spec.kind === "string"
    && chartKinds.has(spec.kind as ChartKind)
    && typeof spec.title === "string"
    && Array.isArray(spec.labels)
    && spec.labels.every((label) => typeof label === "string")
    && Array.isArray(spec.series)
    && spec.series.length > 0
    && spec.series.every((series) => typeof series?.name === "string"
      && Array.isArray(series.values)
      && series.values.length === spec.labels?.length
      && series.values.every(Number.isFinite));
}

function chartOption(spec: ChartSpec): EChartsOption {
  const shared: EChartsOption = {
    color: palette,
    backgroundColor: "transparent",
    animationDuration: 650,
    animationEasing: "cubicOut",
    aria: { enabled: true },
    textStyle: { color: "#dfe8e5", fontFamily: "Inter, Pretendard, sans-serif" },
    title: { text: spec.title, left: 12, top: 8, textStyle: { color: "#edf4f1", fontSize: 14, fontWeight: 600, width: 270, overflow: "truncate" } },
    legend: { top: 36, textStyle: { color: "#9eb2b1", fontSize: 10 } },
    tooltip: {
      trigger: spec.kind === "pie" || spec.kind === "doughnut" ? "item" : "axis",
      backgroundColor: "rgba(3, 15, 23, .96)",
      borderColor: "rgba(207, 173, 105, .65)",
      textStyle: { color: "#eef4f2" },
    },
  };
  if (spec.kind === "pie" || spec.kind === "doughnut") {
    return {
      ...shared,
      series: [{
        name: spec.series[0].name,
        type: "pie",
        radius: spec.kind === "doughnut" ? ["42%", "68%"] : "68%",
        center: ["50%", "63%"],
        avoidLabelOverlap: true,
        itemStyle: { borderColor: "#07151f", borderWidth: 2, borderRadius: 4 },
        label: { color: "#cbd9d6", formatter: "{b}\n{d}%" },
        data: spec.labels.map((name, index) => ({ name, value: spec.series[0].values[index] })),
      }],
    };
  }
  if (spec.kind === "radar") {
    const maxima = spec.labels.map((_, index) => Math.max(1, ...spec.series.map((series) => Math.abs(series.values[index]))) * 1.15);
    return {
      ...shared,
      tooltip: { ...shared.tooltip, trigger: "item" },
      radar: {
        center: ["50%", "63%"],
        radius: "58%",
        indicator: spec.labels.map((name, index) => ({ name, max: maxima[index] })),
        axisName: { color: "#b8c8c5", fontSize: 10 },
        splitLine: { lineStyle: { color: "rgba(132, 199, 207, .18)" } },
        splitArea: { areaStyle: { color: ["rgba(7, 29, 40, .18)", "rgba(7, 29, 40, .42)"] } },
        axisLine: { lineStyle: { color: "rgba(132, 199, 207, .28)" } },
      },
      series: [{
        type: "radar",
        data: spec.series.map((series) => ({ name: series.name, value: series.values, areaStyle: { opacity: .16 } })),
      }],
    };
  }

  const horizontal = spec.kind === "horizontal_bar";
  const categoryAxis = {
    type: "category" as const,
    data: spec.labels,
    axisLabel: { color: "#9eb2b1", interval: "auto" as const },
    axisLine: { lineStyle: { color: "rgba(132, 199, 207, .25)" } },
    axisTick: { show: false },
  };
  const valueAxis = {
    type: "value" as const,
    axisLabel: { color: "#819695" },
    splitLine: { lineStyle: { color: "rgba(132, 199, 207, .11)" } },
  };
  const series = spec.series.map((item) => ({
    name: item.name,
    type: spec.kind === "line" || spec.kind === "area" ? "line" as const : "bar" as const,
    data: item.values,
    smooth: spec.kind === "line" || spec.kind === "area",
    symbolSize: 7,
    stack: spec.kind === "stacked_bar" ? "total" : undefined,
    areaStyle: spec.kind === "area" ? { opacity: .2 } : undefined,
    emphasis: { focus: "series" as const },
    itemStyle: { borderRadius: spec.kind.includes("bar") ? 3 : 0 },
  }));
  return {
    ...shared,
    grid: { top: 68, right: 20, bottom: spec.labels.length > 12 ? 58 : 34, left: 48, containLabel: true },
    xAxis: horizontal ? valueAxis : categoryAxis,
    yAxis: horizontal ? categoryAxis : valueAxis,
    dataZoom: spec.labels.length > 12 ? [{ type: "slider", height: 14, bottom: 8, borderColor: "transparent", fillerColor: "rgba(121, 203, 224, .18)" }] : undefined,
    series,
  };
}

export function ChartArtifact({ artifact }: { artifact: Artifact }) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<EChartsType | undefined>(undefined);
  const [status, setStatus] = useState("차트를 불러오는 중…");

  useEffect(() => {
    const controller = new AbortController();
    let observer: ResizeObserver | undefined;
    void (async () => {
      try {
        const [response, echarts] = await Promise.all([
          fetch(client.artifactUrl(artifact.id), { credentials: "same-origin", signal: controller.signal }),
          import("echarts"),
        ]);
        if (!response.ok) throw new Error("차트 데이터를 불러오지 못했습니다.");
        const spec: unknown = await response.json();
        if (!isChartSpec(spec) || !host.current) throw new Error("지원하지 않는 차트 데이터입니다.");
        chart.current = echarts.init(host.current, undefined, { renderer: "canvas" });
        chart.current.setOption(chartOption(spec));
        observer = new ResizeObserver(() => chart.current?.resize());
        observer.observe(host.current);
        setStatus("");
      } catch (error) {
        if (!controller.signal.aborted) setStatus(error instanceof Error ? error.message : "차트를 표시하지 못했습니다.");
      }
    })();
    return () => {
      controller.abort();
      observer?.disconnect();
      chart.current?.dispose();
      chart.current = undefined;
    };
  }, [artifact.id]);

  const download = () => {
    if (!chart.current) return;
    const link = document.createElement("a");
    link.href = chart.current.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: "#07151f" });
    link.download = artifact.name.split("/").pop() || "chart.png";
    link.click();
  };

  return <section className="chart-artifact">
    <header><div><small>INTERACTIVE CHART</small><b>{artifact.name}</b></div><button type="button" onClick={download} disabled={Boolean(status)}>PNG 다운로드</button></header>
    <div ref={host} className="chart-canvas" aria-label={`${artifact.name} 차트`} />
    {status && <p>{status}</p>}
  </section>;
}
