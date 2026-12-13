import { fmtMoney, fmtPct, moneyUnit } from "./format";
import {
  BALANCE_LINES,
  CASHFLOW_LINES,
  DIVIDEND_LINES,
  INCOME_VIEW_LINES,
  SHARES_LINES,
  type Line,
} from "./statements";
import type { ManualData, Snapshot, StatementRow } from "./types";

// 화면 표와 엑셀 내보내기가 함께 쓰는 실적 표 계산

export const PERIODS = ["quarterly", "annual"] as const;
export type Period = (typeof PERIODS)[number];
export const VIEWS = ["abs", "ratio", "yoy"] as const;
export type View = (typeof VIEWS)[number];

export const PERIOD_LABEL: Record<Period, string> = { quarterly: "분기", annual: "연간" };
export const VIEW_LABEL: Record<View, string> = { abs: "절댓값", ratio: "매출 대비 비중", yoy: "YoY 성장률" };

export type ValueKind = "money" | "perShare" | "shares" | "pct" | "growth";
export type TableRow = {
  label: string;
  strong: boolean;
  sub?: boolean; // 이익률처럼 보조로 보여 주는 줄
  kind: ValueKind;
  values: (number | null)[];
  marked?: boolean; // 각주 번호를 붙일 줄 (순이익·EPS)
};
export type Footnote = { number: number; month: string; auto: string[]; manual?: string };
export type Table = { title: string; unit: string; rows: TableRow[]; footnotes?: Footnote[] };
export type StatementView = {
  months: string[]; // YYYY-MM, 최신이 앞
  fiscalLabels: string[]; // months와 같은 순서의 회계 분기·연도 (예: 2Q27, FY26)
  provisionalMonth: string | null; // 보도자료 기준 잠정치인 달
  marks: (number | null)[]; // months와 같은 순서의 각주 번호
  tables: Table[];
};

type Values = Record<string, number | null>;

const month = (row: StatementRow) => row.date.slice(0, 7);
const yearAgo = (m: string) => shiftMonth(m, -12);

function shiftMonth(m: string, delta: number): string {
  const d = new Date(Date.UTC(Number(m.slice(0, 4)), Number(m.slice(5, 7)) - 1 + delta, 1));
  return d.toISOString().slice(0, 7);
}

// 부호가 바뀌는 구간(흑자·적자 전환)은 성장률이 의미 없어 비워 둔다
function growth(cur: number | null | undefined, prev: number | null | undefined): number | null {
  if (cur == null || prev == null || prev === 0 || cur < 0 !== prev < 0) return null;
  return cur / prev - 1;
}

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

// 화면에 보여 줄 기간 수 (엑셀은 더 길게 내보낸다)
export const SCREEN_LIMIT: Record<Period, number> = { quarterly: 12, annual: 10 };
export const EXPORT_LIMIT: Record<Period, number> = { quarterly: 40, annual: 15 };

// 일회성 요인 판단 기준
const BASELINE_PERIODS = 8; // 직전 몇 개 기간의 중앙값을 "평소"로 볼지
const MIN_BASELINE = 4;
const MATERIAL_SHARE = 0.2; // 순이익(평소 수준과 비교해 큰 쪽)의 20% 이상을 움직인 요인만 각주로 단다

// 순이익·EPS를 크게 움직인 일회성 요인을 재무제표 수치에서 찾아 설명 문장으로 만든다
function detectOneOffs(rows: StatementRow[], currency: string): Map<string, string[]> {
  const unit = moneyUnit(currency).label;
  const money = (v: number) => `${v > 0 ? "+" : ""}${fmtMoney(v, currency)}${unit}`;
  const out = new Map<string, string[]>();

  rows.forEach((row, i) => {
    const v = row.values;
    if (v.netIncome == null) return;
    const prior = rows.slice(Math.max(0, i - BASELINE_PERIODS), i).map((r) => r.values);
    const priorIncome = prior.flatMap((p) => (p.netIncome != null ? [Math.abs(p.netIncome)] : []));
    const reference = Math.max(Math.abs(v.netIncome), priorIncome.length ? median(priorIncome) : 0);
    const candidates: { impact: number; text: string }[] = [];

    if (v.operatingIncome != null && v.pretaxIncome != null) {
      const nonOperating = v.pretaxIncome - v.operatingIncome;
      const history = prior.flatMap((p) =>
        p.operatingIncome != null && p.pretaxIncome != null ? [p.pretaxIncome - p.operatingIncome] : [],
      );
      if (history.length >= MIN_BASELINE) {
        const usual = median(history);
        const investment =
          v.investmentGain != null && Math.abs(v.investmentGain) >= 0.5 * Math.abs(nonOperating - usual)
            ? ` 이 중 투자자산 평가·처분손익 ${money(v.investmentGain)}.`
            : "";
        candidates.push({
          impact: nonOperating - usual,
          text: `영업외손익 ${money(nonOperating)} (직전 기간 평균 ${money(usual)}).${investment}`,
        });
      }
    }

    if (v.pretaxIncome != null && v.pretaxIncome > 0) {
      const rate = 1 - v.netIncome / v.pretaxIncome;
      const history = prior.flatMap((p) =>
        p.pretaxIncome != null && p.pretaxIncome > 0 && p.netIncome != null ? [1 - p.netIncome / p.pretaxIncome] : [],
      );
      if (history.length >= MIN_BASELINE) {
        const usual = median(history);
        const impact = (usual - rate) * v.pretaxIncome;
        candidates.push({
          impact,
          text: `법인세 등 부담률 ${fmtPct(rate)} (직전 기간 평균 ${fmtPct(usual)}) — 순이익 영향 약 ${money(impact)}.`,
        });
      }
    }

    for (const [key, label] of [
      ["restructuring", "구조조정 비용"],
      ["impairment", "자산·영업권 손상차손"],
    ] as const) {
      const amount = v[key];
      if (amount) {
        candidates.push({ impact: amount, text: `${label} ${fmtMoney(Math.abs(amount), currency)}${unit} 반영.` });
      }
    }
    if (v.discontinued) {
      candidates.push({ impact: v.discontinued, text: `중단사업손익 ${money(v.discontinued)} 포함.` });
    }

    const notes = candidates.filter((c) => Math.abs(c.impact) >= MATERIAL_SHARE * reference).map((c) => c.text);
    if (notes.length) out.set(month(row), notes);
  });
  return out;
}

// 회계연도는 끝나는 해로 부른다 (2027년 1월에 끝나는 해 = FY27). 결산월은 연간 재무제표에서 읽는다.
function fiscalLabel(m: string, fiscalYearEndMonth: number, period: Period): string {
  const year = Number(m.slice(0, 4));
  const monthNumber = Number(m.slice(5, 7));
  const fiscalYear = String(monthNumber <= fiscalYearEndMonth ? year : year + 1).slice(2);
  if (period === "annual") return `FY${fiscalYear}`;
  const monthsIntoYear = (monthNumber - fiscalYearEndMonth + 12) % 12;
  if (monthsIntoYear % 3 !== 0) return ""; // 분기 경계가 아닌 달
  return `${monthsIntoYear === 0 ? 4 : monthsIntoYear / 3}Q${fiscalYear}`;
}

const EMPTY_MANUAL: ManualData = { quarterly: {}, annual: {} };

// 매출총이익 − 연구개발비 − 판관비 − 영업이익. 매출의 1% 미만 차이는 반올림·소소한 항목으로 보고 비운다.
function otherOperatingExpenses(v: Values): number | null {
  const { totalRevenue: revenue, grossProfit: gross, researchAndDevelopment: rnd, sellingGeneralAndAdministration: sga, operatingIncome: operating } = v;
  if (gross == null || operating == null || (rnd == null && sga == null) || !revenue) return null;
  const rest = gross - (rnd ?? 0) - (sga ?? 0) - operating;
  return Math.abs(rest) >= 0.01 * Math.abs(revenue) ? rest : null;
}

export function buildStatementView(
  snapshot: Snapshot,
  period: Period,
  view: View,
  manual: ManualData = EMPTY_MANUAL,
  limit = SCREEN_LIMIT[period],
): StatementView {
  const cashflow = snapshot.cashflow[period];
  const balance = snapshot.balance[period];
  const manualOf = (m: string) => manual[period][m] ?? {};

  // Non-GAAP EPS: 직접 입력 > Yahoo 집계. 연간은 그 회계연도 4개 분기가 모두 있을 때만 합산한다.
  const quarterlyNonGaap = (m: string): number | null =>
    manual.quarterly[m]?.nonGaapEPS ?? snapshot.nonGaapEps[m] ?? null;
  const nonGaap = (m: string): number | null => {
    if (period === "quarterly") return quarterlyNonGaap(m);
    if (manual.annual[m]?.nonGaapEPS != null) return manual.annual[m].nonGaapEPS!;
    const quarters = [0, -3, -6, -9].map((d) => quarterlyNonGaap(shiftMonth(m, d)));
    return quarters.every((q) => q !== null) ? Number(quarters.reduce<number>((s, q) => s + q!, 0).toFixed(4)) : null;
  };
  const income: StatementRow[] = snapshot.income[period].map((r) => ({
    date: r.date,
    values: { ...r.values, nonGaapEPS: nonGaap(month(r)), otherOperatingExpenses: otherOperatingExpenses(r.values) },
  }));

  // 배당: 직접 입력한 DPS가 있으면 시가배당률도 그 값으로 다시 계산한다
  const autoDividend = new Map(snapshot.dividend[period].map((r) => [month(r), r.values]));
  const dps = (m: string): number | null => manualOf(m).dps ?? autoDividend.get(m)?.dps ?? null;
  const hasManualDps = Object.values(manual[period]).some((d) => d.dps != null);
  const dividend: StatementRow[] = snapshot.dividend[period].map((r) => {
    const m = month(r);
    const price = r.values.periodEndPrice;
    let dividendYield = r.values.dividendYield;
    if (hasManualDps && price) {
      const trailing = period === "annual" ? [dps(m)] : [0, -3, -6, -9].map((d) => dps(shiftMonth(m, d)));
      if (trailing.every((d) => d !== null)) dividendYield = trailing.reduce<number>((s, d) => s + d!, 0) / price;
    }
    return { date: r.date, values: { dps: dps(m), dividendYield } };
  });

  const months = [...new Set([...income, ...cashflow, ...balance].map(month))].sort().reverse().slice(0, limit);
  const revenue = new Map(income.map((r) => [month(r), r.values.totalRevenue]));
  const moneyLabel = moneyUnit(snapshot.financialCurrency).label;

  // 각주: 자동 감지한 일회성 요인 + 직접 적은 설명. 화면에 보이는 기간에만 왼쪽부터 번호를 붙인다.
  const autoNotes = detectOneOffs(income, snapshot.financialCurrency);
  const footnotes: Footnote[] = [];
  const marks = months.map((m) => {
    const auto = autoNotes.get(m) ?? [];
    const manualNote = manualOf(m).footnote;
    if (auto.length === 0 && !manualNote) return null;
    footnotes.push({ number: footnotes.length + 1, month: m, auto, manual: manualNote });
    return footnotes.length;
  });

  const table = (
    title: string,
    lines: Line[],
    rows: StatementRow[],
    ratioOfRevenue: boolean,
    absUnit?: string,
  ): Table => {
    const byMonth = new Map<string, Values>(rows.map((r) => [month(r), r.values]));
    const showRatio = view === "ratio" && ratioOfRevenue;
    const unit =
      view === "yoy"
        ? "전년 동기 대비"
        : showRatio
          ? "매출 대비 비중"
          : (absUnit ?? `단위: ${lines[0].format === "shares" ? "백만 주" : moneyLabel}`);

    return {
      title,
      unit,
      rows: lines
        // 보여 줄 기간에 값이 없는 항목(예: 은행의 매출원가)은 숨긴다
        .filter((line) => months.some((m) => byMonth.get(m)?.[line.key] != null))
        .map((line) => ({
          label: line.label,
          strong: Boolean(line.strong),
          kind: view === "yoy" ? "growth" : showRatio ? "pct" : line.format,
          values: months.map((m) => {
            const value = byMonth.get(m)?.[line.key] ?? null;
            // 비율 항목(시가배당률)은 증감률이 의미 없어 YoY에서 비운다
            if (view === "yoy") {
              return line.format === "pct" ? null : growth(value, byMonth.get(yearAgo(m))?.[line.key]);
            }
            if (!showRatio) return value;
            const base = revenue.get(m);
            return line.format === "money" && value !== null && base ? value / base : null;
          }),
        })),
    };
  };

  const incomeTable = table("손익계산서", INCOME_VIEW_LINES, income, true);
  incomeTable.footnotes = footnotes;
  for (const row of incomeTable.rows) {
    if (row.label === "순이익" || row.label.includes("EPS (GAAP)")) row.marked = true;
  }
  // 절댓값 보기에는 이익률(GPM·OPM)을 해당 이익 바로 아래에 함께 보여 준다
  if (view === "abs") {
    const byMonth = new Map<string, Values>(income.map((r) => [month(r), r.values]));
    const margin = (label: string, key: string, after: string) => {
      const index = incomeTable.rows.findIndex((r) => r.label === after);
      if (index < 0) return;
      incomeTable.rows.splice(index + 1, 0, {
        label,
        strong: false,
        sub: true,
        kind: "pct",
        values: months.map((m) => {
          const value = byMonth.get(m)?.[key];
          const base = revenue.get(m);
          return value != null && base ? value / base : null;
        }),
      });
    };
    margin("매출총이익률 (GPM)", "grossProfit", "매출총이익");
    margin("영업이익률 (OPM)", "operatingIncome", "영업이익");
  }

  const lastFiscalYearEnd = snapshot.income.annual.at(-1)?.date ?? snapshot.balance.annual.at(-1)?.date;
  const fiscalYearEndMonth = lastFiscalYearEnd ? Number(lastFiscalYearEnd.slice(5, 7)) : 12;

  return {
    months,
    fiscalLabels: months.map((m) => fiscalLabel(m, fiscalYearEndMonth, period)),
    // DART 잠정치는 4분기면 연간 칸도 잠정치다
    provisionalMonth: period === "quarterly" || snapshot.provisional?.kind === "dart" ? (snapshot.provisional?.date.slice(0, 7) ?? null) : null,
    marks,
    tables: [
      incomeTable,
      table("대차대조표", BALANCE_LINES, balance, false),
      table("현금흐름표", CASHFLOW_LINES, cashflow, true),
      table(period === "annual" ? "연말 발행주식 수" : "분기말 발행주식 수", SHARES_LINES, balance, false),
      table(
        "배당",
        DIVIDEND_LINES,
        dividend,
        false,
        `단위: ${snapshot.currency} (주당) · 시가배당률 = 최근 12개월 DPS ÷ 기말 주가`,
      ),
    ],
  };
}
