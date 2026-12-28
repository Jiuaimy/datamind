/**
 * 查询结果展示组件（表格 + 柱状图 + 折线图 + CSV 导出）
 * 自动识别维度列与数值指标列，支持视图切换与一键导出带 BOM 的 UTF-8 CSV。
 */
import { BarChart2, Database, Download, LineChart, Table2 } from "lucide-react";
import { useMemo, useState } from "react";

type ViewMode = "table" | "bar" | "line";

function normalizeRows(data: unknown): Array<Record<string, unknown>> {
  if (Array.isArray(data)) {
    return data.map((item, index) =>
      item && typeof item === "object" && !Array.isArray(item)
        ? (item as Record<string, unknown>)
        : { 序号: index + 1, 值: item },
    );
  }

  if (data && typeof data === "object") {
    return [data as Record<string, unknown>];
  }

  return [{ 值: data ?? "" }];
}

function formatCell(value: unknown) {
  if (value === null || value === undefined) return "-";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function toNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

function formatNumber(n: number) {
  if (Math.abs(n) >= 10000) {
    return `${(n / 10000).toFixed(2)}万`;
  }
  return Number.isInteger(n) ? String(n) : n.toFixed(2);
}

function downloadCsv(columns: string[], rows: Array<Record<string, unknown>>) {
  const escapeCsv = (val: unknown) => {
    const text = formatCell(val).replace(/"/g, '""');
    return /[",\n\r]/.test(text) ? `"${text}"` : text;
  };
  const header = columns.map(escapeCsv).join(",");
  const body = rows.map((row) => columns.map((col) => escapeCsv(row[col])).join(",")).join("\r\n");
  const blob = new Blob([`\uFEFF${header}\r\n${body}`], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `shopkeeper-query-${Date.now()}.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

export function ResultTable({ data }: { data: unknown }) {
  const rows = useMemo(() => normalizeRows(data), [data]);
  const columns = useMemo(
    () =>
      Array.from(
        rows.reduce((keys, row) => {
          Object.keys(row).forEach((key) => keys.add(key));
          return keys;
        }, new Set<string>()),
      ),
    [rows],
  );

  // 自动识别数值列与维度列
  const { labelCol, numericCols } = useMemo(() => {
    const numCols: string[] = [];
    const dimCols: string[] = [];
    for (const col of columns) {
      const hasAnyValue = rows.some((r) => r[col] !== null && r[col] !== undefined);
      const allNumeric =
        hasAnyValue && rows.every((r) => r[col] === null || r[col] === undefined || toNumber(r[col]) !== null);
      if (allNumeric) {
        numCols.push(col);
      } else {
        dimCols.push(col);
      }
    }
    return {
      labelCol: dimCols[0] ?? columns[0] ?? "",
      numericCols: numCols,
    };
  }, [columns, rows]);

  const canChart = rows.length >= 2 && numericCols.length >= 1;
  const [viewMode, setViewMode] = useState<ViewMode>("table");
  const [selectedMetric, setSelectedMetric] = useState<string>("");

  const activeMetric = selectedMetric && numericCols.includes(selectedMetric) ? selectedMetric : numericCols[0] ?? "";

  if (columns.length === 0) {
    return null;
  }

  const chartPoints = canChart
    ? rows.slice(0, 24).map((row, idx) => ({
        label: formatCell(row[labelCol] ?? idx + 1),
        value: toNumber(row[activeMetric]) ?? 0,
      }))
    : [];

  const maxVal = Math.max(...chartPoints.map((p) => p.value), 1);

  return (
    <section className="mt-4 overflow-hidden border border-ink/10 bg-white/70 shadow-line">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-ink/10 px-4 py-3">
        <div className="flex items-center gap-2 text-sm font-semibold text-ink">
          <Database className="h-4 w-4 text-moss" aria-hidden="true" />
          查询结果
          <span className="text-xs font-normal text-ink/50">({rows.length} 行)</span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {canChart && (
            <>
              {numericCols.length > 1 && viewMode !== "table" && (
                <select
                  value={activeMetric}
                  onChange={(e) => setSelectedMetric(e.target.value)}
                  className="border border-ink/15 bg-parchment px-2 py-1 text-xs text-ink outline-none"
                  aria-label="选择图表指标"
                >
                  {numericCols.map((col) => (
                    <option key={col} value={col}>
                      {col}
                    </option>
                  ))}
                </select>
              )}

              <div className="inline-flex border border-ink/15 bg-parchment/70 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setViewMode("table")}
                  className={`flex items-center gap-1 px-2 py-1 transition ${
                    viewMode === "table" ? "bg-ink text-parchment" : "text-ink/70 hover:text-ink"
                  }`}
                >
                  <Table2 className="h-3.5 w-3.5" aria-hidden="true" />
                  表格
                </button>
                <button
                  type="button"
                  onClick={() => setViewMode("bar")}
                  className={`flex items-center gap-1 px-2 py-1 transition ${
                    viewMode === "bar" ? "bg-ink text-parchment" : "text-ink/70 hover:text-ink"
                  }`}
                >
                  <BarChart2 className="h-3.5 w-3.5" aria-hidden="true" />
                  柱状图
                </button>
                <button
                  type="button"
                  onClick={() => setViewMode("line")}
                  className={`flex items-center gap-1 px-2 py-1 transition ${
                    viewMode === "line" ? "bg-ink text-parchment" : "text-ink/70 hover:text-ink"
                  }`}
                >
                  <LineChart className="h-3.5 w-3.5" aria-hidden="true" />
                  折线图
                </button>
              </div>
            </>
          )}

          <button
            type="button"
            onClick={() => downloadCsv(columns, rows)}
            className="flex items-center gap-1 border border-ink/15 bg-white/80 px-2.5 py-1 text-xs text-ink/75 transition hover:border-ink/40 hover:text-ink"
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            导出 CSV
          </button>
        </div>
      </div>

      {viewMode === "table" && (
        <div className="max-h-[360px] overflow-auto">
          <table className="min-w-full border-separate border-spacing-0 text-left text-sm">
            <thead className="sticky top-0 z-10 bg-[#efe6d8]">
              <tr>
                {columns.map((column) => (
                  <th
                    key={column}
                    scope="col"
                    className="border-b border-ink/10 px-4 py-3 font-semibold text-ink/70"
                  >
                    {column}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, rowIndex) => (
                <tr key={rowIndex} className="odd:bg-white/45 even:bg-white/20">
                  {columns.map((column) => (
                    <td key={column} className="border-b border-ink/5 px-4 py-3 text-ink/80">
                      {formatCell(row[column])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {viewMode === "bar" && canChart && (
        <div className="space-y-2.5 p-4">
          <div className="text-xs text-ink/55">
            指标：<span className="font-semibold text-ink">{activeMetric}</span>
            {rows.length > 24 && "（图表仅展示前 24 项）"}
          </div>
          {chartPoints.map((point) => {
            const pct = Math.max(2, (Math.max(point.value, 0) / maxVal) * 100);
            return (
              <div key={point.label} className="grid grid-cols-[120px_1fr_84px] items-center gap-3 text-xs">
                <div className="truncate text-right text-ink/75" title={point.label}>
                  {point.label}
                </div>
                <div className="h-5 w-full bg-ink/5">
                  <div
                    className="h-full bg-moss transition-all duration-300"
                    style={{ width: `${pct}%` }}
                  />
                </div>
                <div className="font-mono text-right text-ink/85">{formatNumber(point.value)}</div>
              </div>
            );
          })}
        </div>
      )}

      {viewMode === "line" && canChart && (
        <div className="p-4">
          <div className="mb-2 text-xs text-ink/55">
            指标趋势：<span className="font-semibold text-ink">{activeMetric}</span>
          </div>
          <svg viewBox="0 0 640 240" className="h-[220px] w-full overflow-visible">
            {[0, 0.25, 0.5, 0.75, 1].map((ratio) => {
              const y = 20 + (1 - ratio) * 170;
              return (
                <g key={ratio}>
                  <line x1={48} y1={y} x2={620} y2={y} stroke="rgba(32,32,29,0.08)" />
                  <text x={42} y={y + 4} textAnchor="end" fontSize="10" fill="rgba(32,32,29,0.5)">
                    {formatNumber(maxVal * ratio)}
                  </text>
                </g>
              );
            })}
            <polyline
              fill="none"
              stroke="#2d5a47"
              strokeWidth="2.5"
              points={chartPoints
                .map((p, i) => {
                  const x = 60 + (i / Math.max(chartPoints.length - 1, 1)) * 548;
                  const y = 190 - (Math.max(p.value, 0) / maxVal) * 170;
                  return `${x},${y}`;
                })
                .join(" ")}
            />
            {chartPoints.map((p, i) => {
              const x = 60 + (i / Math.max(chartPoints.length - 1, 1)) * 548;
              const y = 190 - (Math.max(p.value, 0) / maxVal) * 170;
              return (
                <g key={`${p.label}-${i}`}>
                  <circle cx={x} cy={y} r={4} fill="#2d5a47" />
                  <title>{`${p.label}: ${formatNumber(p.value)}`}</title>
                  <text
                    x={x}
                    y={212}
                    textAnchor="middle"
                    fontSize="10"
                    fill="rgba(32,32,29,0.65)"
                  >
                    {p.label.length > 6 ? `${p.label.slice(0, 6)}…` : p.label}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>
      )}
    </section>
  );
}
