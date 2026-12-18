import "server-only";
import { getAnalysis, getCallNotes, getManualData, getStocks } from "./data";
import { adjustedEarnings, valuationView, type AdjustedEarnings, type OneOffKind } from "./derived";
import { getEarningsCalendar, kstDate, type EarningsEvent } from "./earningsCalendar";
import { FILING_CATEGORIES, MAX_DETAILS_PER_CATEGORY, getFilings } from "./filings";
import {
  fmtDate,
  fmtDateTime,
  fmtLarge,
  fmtMoney,
  fmtMultiple,
  fmtNumber,
  fmtPct,
  fmtPeriod,
  fmtPrice,
  fmtShares,
} from "./format";
import { PERIODS, VIEWS, buildStatementView, type TableRow } from "./statementView";
import { getDoc } from "./store";
import type { Snapshot } from "./types";
import { SNAPSHOT_VERSION, fetchQuotes } from "./yahoo";

// 종목정리 화면을 다른 사이트(RS 대시보드)가 그대로 그릴 수 있게, 화면에 나오는 값을 글자로 만들어 내보낸다.
// 숫자 계산과 표기는 화면과 같은 함수(valuationView, buildStatementView, format.ts)를 쓴다.
// 화면 구성을 바꾸면(src/app/(app)/stocks, components/*Tab.tsx) 여기도 같이 고친다.

export const EXPORT_VERSION = 1;

const sign = (v: number | null | undefined) => (!v ? 0 : v > 0 ? 1 : -1);
const savedSnapshot = async (symbol: string) => {
  const snapshot = await getDoc<Snapshot>(`snapshot:${symbol}`);
  return snapshot?.version === SNAPSHOT_VERSION ? snapshot : null;
};

// ---------- 목록 (src/app/(app)/stocks/page.tsx 와 같은 계산) ----------

const WEEKDAYS = ["일", "월", "화", "수", "목", "금", "토"];

// 한국 시간으로 "10/15 (목) 21:30"
function when(iso: string) {
  const kst = new Date(new Date(iso).getTime() + 9 * 3600_000);
  const hm = `${String(kst.getUTCHours()).padStart(2, "0")}:${String(kst.getUTCMinutes()).padStart(2, "0")}`;
  return `${kst.getUTCMonth() + 1}/${kst.getUTCDate()} (${WEEKDAYS[kst.getUTCDay()]}) ${hm}`;
}

const event = (e: EarningsEvent) => ({ when: when(e.date), name: e.name, symbol: e.symbol, estimate: e.estimate });

export async function exportList() {
  const stocks = await getStocks();
  const quotes = await fetchQuotes(stocks.map((s) => s.symbol));
  const currencies = new Set(Object.values(quotes).map((q) => q.currency));
  currencies.delete("USD");
  Object.assign(quotes, await fetchQuotes([...currencies].map((c) => `${c}=X`)));
  const snapshots = await Promise.all(stocks.map((s) => savedSnapshot(s.symbol)));
  const calendar = await getEarningsCalendar();

  const rows = stocks.map((stock, i) => {
    const snap = snapshots[i];
    const q = quotes[stock.symbol];
    const v = snap ? valuationView(snap).values : undefined;
    const currency = q?.currency ?? snap?.currency ?? "USD";
    const price = q?.price ?? snap?.quote.price ?? null;
    const changePercent = q ? q.changePercent : (snap?.quote.changePercent ?? null);
    const rate = currency === "USD" ? 1 : quotes[`${currency}=X`]?.price;
    const scale = q?.price && snap?.quote.price ? q.price / snap.quote.price : 1;
    const fromSnapshot = (key: "trailingPE" | "forwardPE") => (v?.[key] != null ? v[key]! * scale : null);
    const korean = /\.(KS|KQ)$/.test(stock.symbol);
    const adjusted = snap ? adjustedEarnings(snap, price) : null;
    const per = adjusted ? adjusted.pe : (q?.trailingPE ?? null);
    const fwdPer = korean ? fromSnapshot("forwardPE") : (q?.forwardPE ?? fromSnapshot("forwardPE"));
    const marketCap =
      snap?.marketCapShares && price ? price * snap.marketCapShares : (q?.marketCap ?? snap?.quote.marketCap ?? null);
    return {
      symbol: stock.symbol,
      name: stock.name,
      path: stock.path,
      hasData: Boolean(snap),
      price: fmtPrice(price, currency),
      change: fmtPct(changePercent, 2, true),
      changeDir: sign(changePercent),
      marketCap: fmtLarge(marketCap, currency),
      per: fmtMultiple(per),
      reportedPer: fmtMultiple(adjusted?.reportedPe),
      fwdPer: fmtMultiple(fwdPer),
      peg: fmtNumber(v?.pegRatio, 2),
      roe: fmtPct(v?.returnOnEquity, 1),
      // 정렬용 숫자: 등락률, 달러로 바꾼 시가총액, PER, Fwd PER, PEG, ROE
      sort: [
        changePercent,
        marketCap != null && rate ? marketCap / rate : null,
        per,
        fwdPer,
        v?.pegRatio ?? null,
        v?.returnOnEquity ?? null,
      ],
    };
  });

  return {
    version: EXPORT_VERSION,
    exportedAt: new Date().toISOString(),
    exportedAtText: fmtDateTime(new Date().toISOString()),
    stocks: rows,
    calendar: calendar && {
      from: calendar.from,
      to: calendar.to,
      updatedAt: fmtDateTime(calendar.updatedAt),
      thisWeek: calendar.events.filter((e) => kstDate(e.date) <= calendar.to).map(event),
      later: calendar.events
        .filter((e) => kstDate(e.date) > calendar.to)
        .slice(0, 5)
        .map(event),
    },
  };
}

// ---------- 종목 하나 ----------

function cellText(row: TableRow, value: number | null, currency: string): string {
  if (row.kind === "growth") return fmtPct(value, 1, true);
  if (row.kind === "pct") return fmtPct(value);
  if (row.kind === "shares") return fmtShares(value);
  if (row.kind === "perShare") return fmtNumber(value);
  return fmtMoney(value, currency);
}

// 실적 탭 (components/FinancialsTab.tsx)
async function financials(snapshot: Snapshot) {
  const manual = await getManualData(snapshot.symbol);
  const currency = snapshot.financialCurrency;
  const notices: { warn: boolean; text: string; link?: { label: string; url: string }; after?: string }[] = [];
  if (snapshot.incomeFromSummary) {
    notices.push({
      warn: true,
      text: "이 종목은 Yahoo Finance가 분기 재무제표를 주지 않아, 분기 손익은 Yahoo 실적 요약의 매출과 순이익만 표시합니다(최근 4개 분기까지 쌓아 갑니다).",
    });
  }
  const p = snapshot.provisional;
  if (p?.kind === "yahoo") {
    notices.push({
      warn: true,
      text: `${fmtPeriod(p.date)} 분기는 Yahoo Finance 재무제표에 아직 올라오지 않아, `,
      link: { label: "Yahoo 실적 요약", url: p.url },
      after: "의 매출과 순이익만 잠정치로 넣었습니다. 나머지 항목은 정식 재무제표가 올라오면 채워집니다.",
    });
  } else if (p?.kind === "dart") {
    notices.push({
      warn: true,
      text: `${fmtPeriod(p.date)} 분기는 정기보고서(분기·반기·사업보고서) 제출 전이라 `,
      link: { label: "DART 잠정실적 공시", url: p.url },
      after:
        "에서 읽은 잠정치이며, 정기보고서가 제출되면 자동으로 확정치로 바뀝니다. 매출·영업이익·세전이익·순이익은 공시 값이고, 희석 EPS는 지배주주 순이익을 직전 분기 주식 수로 나눠 계산했습니다. 나머지 항목과 현금흐름표·대차대조표는 정기보고서가 제출되면 채워집니다.",
    });
  } else if (p) {
    notices.push({
      warn: true,
      text: `${fmtPeriod(p.date)} 분기는 정기보고서(10-Q·10-K) 제출 전이라 `,
      link: { label: "실적발표 보도자료", url: p.url },
      after:
        "에서 읽은 잠정치입니다. 손익계산서와 대차대조표 주요 항목만 있고, 현금흐름표와 연간 수치는 정기보고서가 제출되면 채워집니다.",
    });
  }
  if (snapshot.convertedFrom) {
    notices.push({
      warn: false,
      text: `${snapshot.convertedFrom} 재무제표를 ${currency}로 환산했습니다. 손익·현금흐름은 기간 평균 환율, 대차대조표는 기말 환율 기준입니다.`,
    });
  }

  const periods = Object.fromEntries(
    PERIODS.map((period) => {
      const views = Object.fromEntries(
        VIEWS.map((view) => {
          const built = buildStatementView(snapshot, period, view, manual);
          return [
            view,
            {
              months: built.months.map((m, i) => ({
                label: fmtPeriod(m),
                fiscal: built.fiscalLabels[i],
                provisional: m === built.provisionalMonth,
              })),
              marks: built.marks,
              tables: built.tables.map((table) => ({
                title: table.title,
                unit: table.unit,
                rows: table.rows.map((row) => ({
                  label: row.label,
                  strong: row.strong,
                  sub: Boolean(row.sub),
                  marked: Boolean(row.marked),
                  cells: row.values.map((value) => cellText(row, value, currency)),
                  // 성장률 줄만 색을 입힌다(상승 빨강, 하락 파랑)
                  dirs: row.kind === "growth" ? row.values.map(sign) : undefined,
                  has: row.marked ? row.values.map((value) => value !== null) : undefined,
                })),
                footnotes: (table.footnotes ?? []).map((note) => ({
                  number: note.number,
                  month: fmtPeriod(note.month),
                  manual: note.manual ?? null,
                  auto: note.auto,
                })),
              })),
            },
          ];
        }),
      );
      return [period, views];
    }),
  );

  return {
    source: `재무제표 출처: ${snapshot.financialsSource} · 배당·주가·Non-GAAP EPS: Yahoo Finance (직접 입력한 값이 우선)`,
    notices,
    periods,
  };
}

// 밸류에이션 탭 (components/ValuationTab.tsx)
type Metric = { label: string; key: string; format: "multiple" | "pct" | "number" | "price" | "count" };

const GROUPS: { title: string; metrics: Metric[] }[] = [
  {
    title: "밸류에이션",
    metrics: [
      { label: "PER (최근 12개월, 일회성 제외)", key: "adjustedPE", format: "multiple" },
      { label: "PER (공시 EPS 기준)", key: "trailingPE", format: "multiple" },
      { label: "Fwd PER", key: "forwardPE", format: "multiple" },
      { label: "PEG", key: "pegRatio", format: "number" },
      { label: "PBR", key: "priceToBook", format: "multiple" },
      { label: "PSR", key: "priceToSales", format: "multiple" },
      { label: "EV/EBITDA", key: "evToEbitda", format: "multiple" },
      { label: "EV/매출", key: "evToRevenue", format: "multiple" },
      { label: "FCF 수익률 (최근 4분기)", key: "fcfYield", format: "pct" },
    ],
  },
  {
    title: "수익성",
    metrics: [
      { label: "ROE", key: "returnOnEquity", format: "pct" },
      { label: "ROA", key: "returnOnAssets", format: "pct" },
      { label: "매출총이익률", key: "grossMargins", format: "pct" },
      { label: "영업이익률", key: "operatingMargins", format: "pct" },
      { label: "순이익률", key: "profitMargins", format: "pct" },
    ],
  },
  {
    title: "성장 · 주당지표",
    metrics: [
      { label: "매출 성장률 (전년 동기 대비)", key: "revenueGrowth", format: "pct" },
      { label: "이익 성장률 (전년 동기 대비)", key: "earningsGrowth", format: "pct" },
      { label: "EPS (최근 12개월, 일회성 제외)", key: "adjustedEps", format: "number" },
      { label: "EPS (최근 12개월, 공시)", key: "trailingEps", format: "number" },
      { label: "EPS (Fwd)", key: "forwardEps", format: "number" },
    ],
  },
  {
    title: "배당 · 재무 · 애널리스트",
    metrics: [
      { label: "배당수익률", key: "dividendYield", format: "pct" },
      { label: "부채비율 (부채/자본)", key: "debtToEquity", format: "pct" },
      { label: "베타", key: "beta", format: "number" },
      { label: "평균 목표주가", key: "targetMeanPrice", format: "price" },
      { label: "목표주가 괴리율", key: "targetUpside", format: "pct" },
      { label: "애널리스트 수", key: "numberOfAnalystOpinions", format: "count" },
    ],
  },
];

const ESTIMATE_PERIOD: Record<string, string> = {
  "0q": "이번 분기",
  "+1q": "다음 분기",
  "0y": "이번 회계연도",
  "+1y": "다음 회계연도",
};

const RECOMMENDATION: Record<string, string> = {
  strong_buy: "적극 매수",
  buy: "매수",
  hold: "보유",
  underperform: "비중 축소",
  sell: "매도",
};

const ONE_OFF_LABEL: Record<OneOffKind, string> = {
  investment: "투자자산 평가·처분손익",
  nonop: "평소와 다른 영업외손익",
  restructuring: "구조조정 비용",
  impairment: "손상차손",
  tax: "평소 세율과 다른 세금 효과",
  discontinued: "중단사업손익",
};

// 순이익의 2% 이상을 움직인 일회성 항목만 설명에 쓴다(계산에는 모두 반영)
function materialItems(adjusted: AdjustedEarnings) {
  const reference = Math.max(Math.abs(adjusted.gaapNetIncome ?? 0), Math.abs(adjusted.netIncome ?? 0));
  return adjusted.items.filter((i) => Math.abs(i.amount) >= 0.02 * reference);
}

function adjustedNote(adjusted: AdjustedEarnings, currency: string): string {
  if (adjusted.nonopProfit) {
    const { operatingIncome, nonOperating } = adjusted.nonopProfit;
    return (
      `최근 4개 분기 영업손익은 −${fmtLarge(Math.abs(operatingIncome), currency)}로 적자인데, 영업외이익 +${fmtLarge(nonOperating, currency)}로 세전 흑자가 났습니다. ` +
      `분기 자료가 짧아 이 영업외이익이 일회성인지 가리지 못해 일회성 제외 PER은 표시하지 않습니다. 공시 EPS 기준 PER은 아래에 따로 적었습니다.`
    );
  }
  if (!adjusted.checked) {
    return "분기별 세전이익·EPS 자료가 충분하지 않아 일회성 항목을 확인하지 못했습니다. PER은 공시(Yahoo·네이버) EPS 그대로입니다.";
  }
  const eps = `EPS ${fmtNumber(adjusted.reportedEps)} → ${fmtNumber(adjusted.eps)}`;
  const items = materialItems(adjusted);
  if (!items.length) return `최근 4개 분기에 큰 일회성 항목은 없습니다(공시 ${eps}).`;
  const signed = (v: number) => `${v >= 0 ? "+" : "−"}${fmtLarge(Math.abs(v), currency)}`;
  const list = items
    .map(
      (i) =>
        `${fmtPeriod(i.date)} 분기 ${ONE_OFF_LABEL[i.kind]} ${signed(i.amount)}${i.kind === "tax" || i.kind === "discontinued" ? "" : "(세전)"}`,
    )
    .join(", ");
  return (
    `PER은 최근 12개월 EPS에서 일회성 손익을 뺀 값으로 계산합니다. 뺀 항목: ${list}. ` +
    `세전 항목은 평소 세율(${fmtPct(adjusted.taxRate, 0)})로 세금 효과를 반영했고, 그 결과 ${eps}입니다. ` +
    `공시에 따로 표시되지 않는 영업 안의 일회성 비용(소송비 등)은 반영하지 못합니다. ROE·순이익률은 공시 기준입니다.`
  );
}

function valuation(snapshot: Snapshot) {
  const { currency, financialCurrency } = snapshot;
  const { values, captions, adjusted } = valuationView(snapshot);
  const hasOneOffs = adjusted.checked && materialItems(adjusted).length > 0;
  const format = (m: Metric) => {
    const v = values[m.key];
    if (m.format === "multiple") return fmtMultiple(v);
    if (m.format === "pct") return fmtPct(v);
    if (m.format === "price") return fmtPrice(v, currency);
    if (m.format === "count") return v == null ? "–" : `${v}명`;
    return fmtNumber(v);
  };
  return {
    sources: snapshot.valuationNotes ? `Yahoo Finance 외 출처: ${snapshot.valuationNotes.join(" · ")}` : null,
    note: adjustedNote(adjusted, financialCurrency),
    hasOneOffs,
    groups: GROUPS.map((group) => ({
      title: group.title,
      rows: [
        ...group.metrics.map((m) => ({ label: m.label, caption: captions[m.key] ?? null, value: format(m) })),
        ...(group.title.includes("애널리스트")
          ? [
              {
                label: "투자의견 컨센서스",
                caption: null,
                value: snapshot.recommendation
                  ? (RECOMMENDATION[snapshot.recommendation] ?? snapshot.recommendation)
                  : "–",
              },
            ]
          : []),
      ],
    })),
    estimates: snapshot.estimates.map((e) => ({
      period: ESTIMATE_PERIOD[e.period] ?? e.period,
      end: e.endDate ? `~${fmtPeriod(e.endDate)}` : null,
      eps: fmtNumber(e.epsAvg),
      epsGrowth: fmtPct(e.epsGrowth, 1, true),
      revenue: fmtLarge(e.revenueAvg, financialCurrency),
      revenueGrowth: fmtPct(e.revenueGrowth, 1, true),
    })),
  };
}

// 실적발표 탭 (components/EarningsTab.tsx)
// 서프라이즈 ±1% 이내는 부합으로 본다
function surpriseResult(pct: number | null): "beat" | "inline" | "miss" | null {
  if (pct === null) return null;
  if (pct > 0.01) return "beat";
  if (pct < -0.01) return "miss";
  return "inline";
}

async function earnings(snapshot: Snapshot) {
  const notes = await getCallNotes(snapshot.symbol);
  const upcoming = snapshot.estimates.find((e) => e.period === "0q");
  // Yahoo 목록에 오르기 전에 정리한 콜은 "quarter:FY2027 Q1" 로 들어 있다. 목록에 오르면 그 콜에 붙이고, 아직이면 맨 위에 따로 보인다.
  const noteOf = (c: { url: string; quarter: string }) => notes[c.url] ?? notes[`quarter:${c.quarter}`];
  const DAY = 86400000;
  const early = Object.entries(notes)
    .filter(([k, n]) => k.startsWith("quarter:") && n.date)
    .map(([k, n]) => ({ title: "", quarter: k.slice(8), date: n.date!, url: n.sourceUrl ?? "" }))
    .filter(
      (e) =>
        !snapshot.calls.some(
          (c) => c.quarter === e.quarter || Math.abs(Date.parse(c.date) - Date.parse(e.date)) < 10 * DAY,
        ),
    );
  const calls = [...early, ...snapshot.calls].sort((a, b) => b.date.localeCompare(a.date));
  const sourceNames = new Set(calls.flatMap((c) => (noteOf(c) ? [noteOf(c)!.sourceName ?? "Yahoo Finance"] : [])));
  return {
    epsHistory: snapshot.epsHistory.map((h) => ({
      quarter: fmtPeriod(h.quarter),
      actual: fmtNumber(h.epsActual),
      estimate: fmtNumber(h.epsEstimate),
      surprise: fmtPct(h.surprisePercent, 1, true),
      result: surpriseResult(h.surprisePercent),
    })),
    next:
      snapshot.nextEarningsDate || upcoming
        ? {
            date: fmtDate(snapshot.nextEarningsDate),
            estimate: upcoming
              ? `예상 EPS ${fmtNumber(upcoming.epsAvg)} · 예상 매출 ${fmtLarge(upcoming.revenueAvg, snapshot.financialCurrency)}`
              : null,
          }
        : null,
    callSources: sourceNames.size ? [...sourceNames].join(", ") : "Yahoo Finance",
    yahooCallsUrl: `https://finance.yahoo.com/quote/${encodeURIComponent(snapshot.symbol)}/earnings-calls/`,
    calls: calls.map((call) => {
      const note = noteOf(call);
      return {
        quarter: call.quarter,
        date: fmtDate(call.date),
        url: note?.sourceUrl ?? call.url,
        note: note
          ? {
              management: note.management,
              qa: note.qa,
              footer: `원문 출처: ${note.sourceName ?? "Yahoo Finance"} · 최종 수정 ${fmtDateTime(note.updatedAt)}`,
            }
          : null,
      };
    }),
  };
}

// 공시 탭 (components/FilingsTab.tsx)
async function filings(symbol: string) {
  const list = await getFilings(symbol);
  const source = list.filings[0]?.source ?? (/\.(KS|KQ)$/.test(symbol) ? "DART" : "SEC");
  return {
    info: `출처: ${source === "DART" ? "DART 전자공시" : "SEC EDGAR"} · 최근 2년 · 제목을 누르면 원문이 새 창으로 열립니다 · 수집 ${fmtDateTime(list.fetchedAt)}`,
    total: list.filings.length,
    groups: FILING_CATEGORIES.map((category) => {
      const all = list.filings.filter((f) => f.category === category.id);
      const shown = all.slice(0, MAX_DETAILS_PER_CATEGORY);
      const orderTable = category.id === "orders" && shown.some((f) => f.order);
      return {
        id: category.id,
        label: category.label,
        count: all.length,
        orderTable,
        items: shown.map((f) =>
          orderTable
            ? {
                date: f.date,
                url: f.url,
                title: f.order?.name ?? f.title,
                amended: f.title.includes("정정"),
                counterparty: f.order?.counterparty ?? "–",
                amount: fmtLarge(f.order?.amount, "KRW"),
                revenueShare: fmtPct(f.order?.revenueShare),
                term: f.order?.start ? `${f.order.start} ~ ${f.order.end ?? ""}` : "–",
              }
            : {
                date: f.date,
                url: f.url,
                title: f.title,
                summary: f.summary ?? (f.filer && f.source === "SEC" ? f.filer : ""),
              },
        ),
      };
    }),
  };
}

export async function exportStock(symbol: string) {
  const stock = (await getStocks()).find((s) => s.symbol === symbol);
  if (!stock) return null;
  const snapshot = await savedSnapshot(symbol);
  const base = { version: EXPORT_VERSION, symbol, name: stock.name, path: stock.path };
  if (!snapshot) return { ...base, hasData: false as const };

  const { quote, currency } = snapshot;
  const { values } = valuationView(snapshot);
  const [analysis, fin, earn, fil] = await Promise.all([
    getAnalysis(symbol),
    financials(snapshot),
    earnings(snapshot),
    filings(symbol),
  ]);
  return {
    ...base,
    hasData: true as const,
    // 종목 화면 머리 (src/app/(app)/stocks/[symbol]/page.tsx)
    header: {
      price: fmtPrice(quote.price, currency),
      change: fmtPct(quote.changePercent, 2, true),
      changeDir: sign(quote.change),
      asOf: `${snapshot.exchange ?? ""} · ${fmtDateTime(quote.time)} 기준`,
      fetchedAt: `수집 ${fmtDateTime(snapshot.fetchedAt)}`,
      stats: [
        { label: "시가총액", value: fmtLarge(quote.marketCap, currency) },
        { label: "PER (일회성 제외)", value: fmtMultiple(values.adjustedPE) },
        { label: "Fwd PER", value: fmtMultiple(values.forwardPE) },
        { label: "ROE", value: fmtPct(values.returnOnEquity) },
        {
          label: "52주 범위",
          value: `${fmtPrice(quote.fiftyTwoWeekLow, currency)} ~ ${fmtPrice(quote.fiftyTwoWeekHigh, currency)}`,
        },
        {
          label: "다음 실적발표",
          value:
            snapshot.nextEarningsDate && Date.parse(snapshot.nextEarningsDate) < Date.parse(snapshot.fetchedAt)
              ? `${fmtDate(snapshot.nextEarningsDate)} 발표 완료`
              : fmtDate(snapshot.nextEarningsDate),
        },
      ],
    },
    financials: fin,
    analysis: analysis?.markdown.trim()
      ? { markdown: analysis.markdown, updatedAt: `최종 수정 ${fmtDateTime(analysis.updatedAt)}` }
      : null,
    earnings: earn,
    valuation: valuation(snapshot),
    filings: fil,
  };
}
