import "server-only";
import YahooFinance from "yahoo-finance2";
import { BALANCE_LINES, CASHFLOW_LINES, INCOME_LINES, SHARES_LINES, lineKeys, type Line } from "./statements";
import { fetchNaverValuation } from "./naver";
import { fetchDartStatements } from "./dart";
import { fetchSecStatements } from "./sec";
import { normalizeSplitEps, type Split } from "./splits";
import type { EarningsCall, HomeQuote, Snapshot, Statement, StatementRow } from "./types";

const yf = new YahooFinance({ suppressNotices: ["yahooSurvey"] });
// 컨퍼런스콜 목록 전용: 라이브러리가 모르는 모듈을 요청하므로 옵션 검증 경고를 끈다
const yfUnchecked = new YahooFinance({ suppressNotices: ["yahooSurvey"], validation: { logOptionsErrors: false } });

// 저장 형식이 바뀌면 올려서 기존 데이터를 다시 받게 한다
export const SNAPSHOT_VERSION = 10;
export const YAHOO_SOURCE = "Yahoo Finance";

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

function iso(v: unknown): string | null {
  if (v instanceof Date) return v.toISOString();
  if (typeof v === "string") return v;
  if (typeof v === "number") return new Date(v < 1e12 ? v * 1000 : v).toISOString();
  return null;
}

async function fetchStatement(
  symbol: string,
  type: "quarterly" | "annual",
  module: "financials" | "cash-flow" | "balance-sheet",
  keys: string[],
): Promise<StatementRow[]> {
  try {
    const raw = (await yf.fundamentalsTimeSeries(
      symbol,
      { period1: "2015-01-01", type, module },
      { validateResult: false },
    )) as Record<string, unknown>[];
    return raw
      .map((r) => ({
        date: iso(r.date) ?? "",
        values: Object.fromEntries(keys.map((k) => [k, num(r[k])])),
      }))
      // 첫 번째 키(매출·영업현금흐름·자산총계)가 비어 있는 불완전한 기간은 제외
      .filter((r) => r.date && r.values[keys[0]] !== null)
      .sort((a, b) => a.date.localeCompare(b.date));
  } catch {
    return []; // ETF 등 재무제표가 없는 종목
  }
}

type FxPoint = { date: string; rate: number };

async function fetchFx(from: string, to: string): Promise<FxPoint[]> {
  const chart = await yf.chart(`${from}${to}=X`, { period1: "2014-01-01", interval: "1d" });
  return chart.quotes.flatMap((q) => (q.close ? [{ date: q.date.toISOString().slice(0, 10), rate: q.close }] : []));
}

const monthsBefore = (date: string, months: number) => {
  const d = new Date(date);
  d.setUTCMonth(d.getUTCMonth() - months);
  return d.toISOString().slice(0, 10);
};

// 손익·현금흐름은 기간 평균 환율, 대차대조표는 기말 환율로 환산한다
function convertStatement(statement: Statement, lines: Line[], fx: FxPoint[], method: "average" | "closing"): Statement {
  const convertible = new Set(lines.filter((l) => l.format !== "shares").map((l) => l.key));
  const rateFor = (date: string, spanMonths: number): number | null => {
    const end = date.slice(0, 10);
    const upToEnd = fx.filter((p) => p.date <= end);
    if (upToEnd.length === 0) return null;
    if (method === "closing") return upToEnd[upToEnd.length - 1].rate;
    const start = monthsBefore(end, spanMonths);
    const window = upToEnd.filter((p) => p.date > start);
    return window.length ? window.reduce((sum, p) => sum + p.rate, 0) / window.length : upToEnd[upToEnd.length - 1].rate;
  };
  const convert = (rows: StatementRow[], spanMonths: number) =>
    rows.map((row) => {
      const rate = rateFor(row.date, spanMonths);
      return {
        date: row.date,
        values: Object.fromEntries(
          Object.entries(row.values).map(([key, v]) => [
            key,
            convertible.has(key) ? (v === null || rate === null ? null : v * rate) : v,
          ]),
        ),
      };
    });
  return { quarterly: convert(statement.quarterly, 3), annual: convert(statement.annual, 12) };
}

type PriceHistory = {
  closes: { date: string; close: number }[];
  dividends: { date: string; amount: number }[];
  splits: Split[];
};

async function fetchPriceHistory(symbol: string): Promise<PriceHistory | null> {
  try {
    const chart = await yf.chart(symbol, { period1: "2013-01-01", interval: "1d", events: "div|split" });
    const day = (d: Date) => d.toISOString().slice(0, 10);
    return {
      closes: chart.quotes.flatMap((q) => (q.close ? [{ date: day(q.date), close: q.close }] : [])),
      dividends: (chart.events?.dividends ?? []).map((d) => ({ date: day(d.date), amount: d.amount })),
      splits: (chart.events?.splits ?? []).flatMap((s) =>
        s.numerator > 0 && s.denominator > 0 && s.numerator !== s.denominator
          ? [{ date: day(s.date), factor: s.numerator / s.denominator }]
          : [],
      ),
    };
  } catch {
    return null;
  }
}

// 각 결산 기간의 DPS(배당락일 기준 합계)와 당시 시가배당률(최근 12개월 DPS ÷ 기말 주가)
function dividendRows(periodEnds: string[], spanMonths: number, history: PriceHistory | null): StatementRow[] {
  if (!history) return [];
  const paidBetween = (start: string, end: string) =>
    history.dividends.filter((d) => d.date > start && d.date <= end).reduce((sum, d) => sum + d.amount, 0);
  return periodEnds.map((date) => {
    const end = date.slice(0, 10);
    const price = history.closes.findLast((c) => c.date <= end)?.close ?? null;
    return {
      date,
      values: {
        dps: paidBetween(monthsBefore(end, spanMonths), end),
        dividendYield: price ? paidBetween(monthsBefore(end, 12), end) / price : null,
        periodEndPrice: price, // 직접 입력한 DPS로 시가배당률을 다시 계산할 때 쓴다
      },
    };
  });
}

type YahooTranscript = {
  title?: string;
  fiscalYear?: number;
  fiscalPeriod?: string;
  date?: number;
  url?: string;
};

type YahooEarningsExtras = {
  earningsCallTranscripts?: { transcripts?: YahooTranscript[] };
  earningsNonGaap?: { earningsChart?: { quarterly?: { actual?: number; periodEndDate?: number }[] } };
};

// Yahoo Finance의 컨퍼런스콜 목록과 Non-GAAP EPS(최근 4개 분기).
// 라이브러리가 아직 모르는 모듈이라 옵션·결과 검증을 끄고 호출한다.
async function fetchEarningsExtras(
  symbol: string,
): Promise<{ calls: EarningsCall[]; nonGaapEps: Record<string, number> }> {
  try {
    const result = (await yfUnchecked.quoteSummary(
      symbol,
      { modules: ["earningsCallTranscripts", "earningsNonGaap"] as unknown as ["price"] },
      { validateResult: false, validateOptions: false },
    )) as YahooEarningsExtras;
    const nonGaapEps = Object.fromEntries(
      (result.earningsNonGaap?.earningsChart?.quarterly ?? []).flatMap((q) =>
        typeof q.actual === "number" && q.periodEndDate
          ? [[new Date(q.periodEndDate * 1000).toISOString().slice(0, 7), q.actual] as const]
          : [],
      ),
    );
    const listed = (result.earningsCallTranscripts?.transcripts ?? [])
      .filter((t) => t.url?.startsWith("https://finance.yahoo.com/") && t.date)
      // 실적발표 뒤에 따로 여는 후속 질의 콜(마이크론의 "Post Call")은 싣지 않는다
      .filter((t) => !/post call/i.test(t.title ?? ""))
      .map((t) => ({
        title: t.title ?? "",
        quarter: `FY${t.fiscalYear} ${t.fiscalPeriod}`,
        date: new Date(t.date! * 1000).toISOString(),
        url: t.url!,
      }))
      .sort((a, b) => a.date.localeCompare(b.date));
    // 한 분기에 콜이 여러 개 올라와 있으면 먼저 열린 것(본 실적발표 콜) 하나만 남긴다
    const byQuarter = new Map<string, EarningsCall>();
    for (const call of listed) if (!byQuarter.has(call.quarter)) byQuarter.set(call.quarter, call);
    const calls = [...byQuarter.values()].sort((a, b) => b.date.localeCompare(a.date)).slice(0, 12);
    return { calls, nonGaapEps };
  } catch {
    return { calls: [], nonGaapEps: {} };
  }
}

const SUMMARY_MODULES = [
  "price",
  "summaryDetail",
  "defaultKeyStatistics",
  "financialData",
  "earningsHistory",
  "earningsTrend",
  "calendarEvents",
  "earnings",
] as const;

function fetchFullSummary(symbol: string) {
  return yf.quoteSummary(symbol, { modules: [...SUMMARY_MODULES] });
}

async function fetchSummary(symbol: string) {
  try {
    return await fetchFullSummary(symbol);
  } catch {
    // 한 종목만 응답 모양이 스키마와 어긋날 때가 있다(예: IREN의 epsActual 없는 실적 이력 항목).
    // 그럴 때는 검증 없이 다시 받고, 그래도 안 되면 시세만 받는다.
    try {
      return (await yfUnchecked.quoteSummary(symbol, { modules: [...SUMMARY_MODULES] }, { validateResult: false })) as Awaited<
        ReturnType<typeof fetchFullSummary>
      >;
    } catch {
      return await yf.quoteSummary(symbol, { modules: ["price", "summaryDetail"] });
    }
  }
}

// Yahoo 재무제표가 아직 최근 분기를 싣지 않았을 때, Yahoo 실적 요약(financialsChart)의 매출·순이익으로 잠정 분기를 만든다.
// 실적 요약의 분기 이름은 회계 분기라서, 재무제표의 마지막 분기와 매출이 같은 항목을 찾아 그 바로 다음 분기만 쓴다.
type ChartQuarter = { date?: string; revenue?: unknown; earnings?: unknown };
function yahooProvisionalRow(chart: ChartQuarter[], rows: StatementRow[]): StatementRow | null {
  const last = rows.at(-1);
  const lastRevenue = last?.values.totalRevenue;
  if (!last || !lastRevenue) return null;
  const index = chart.findIndex((q) => {
    const revenue = num(q.revenue);
    return revenue !== null && Math.abs(revenue / lastRevenue - 1) < 0.005;
  });
  if (index < 0 || index !== chart.length - 2) return null;
  const revenue = num(chart[index + 1].revenue);
  if (revenue === null) return null;
  // 다음 분기 말일 = 마지막 결산월의 3개월 뒤 말일
  const end = new Date(`${last.date.slice(0, 10)}T00:00:00Z`);
  end.setUTCDate(1);
  end.setUTCMonth(end.getUTCMonth() + 4);
  end.setUTCDate(0);
  const date = last.date.length > 10 ? end.toISOString() : end.toISOString().slice(0, 10);
  const blank = Object.fromEntries(Object.keys(last.values).map((key) => [key, null]));
  return { date, values: { ...blank, totalRevenue: revenue, netIncome: num(chart[index + 1].earnings) } };
}

// Yahoo가 분기 손익계산서를 아예 주지 않는 종목(키오시아 등)은 실적 요약의 분기 매출·순이익으로 표를 채운다.
// 실적 요약의 date는 달력 기준 분기다(예: "1Q2026" = 2026년 1~3월).
function summaryIncomeRows(chart: ChartQuarter[], keys: string[]): StatementRow[] {
  return chart.flatMap((q) => {
    const m = /^([1-4])Q(\d{4})$/.exec(q.date ?? "");
    const revenue = num(q.revenue);
    if (!m || revenue === null) return [];
    const date = new Date(Date.UTC(Number(m[2]), Number(m[1]) * 3, 0)).toISOString().slice(0, 10);
    const blank = Object.fromEntries(keys.map((key) => [key, null]));
    return [{ date, values: { ...blank, totalRevenue: revenue, netIncome: num(q.earnings) } }];
  });
}

// 잘못된 심볼이면 예외를 던진다.
// reportCurrency를 주면 재무제표와 매출 추정치를 그 통화로 환산한다 (예: TSMC ADR의 TWD → USD).
// knownPeriodEnds: 이전에 받아 둔 결산일. 배당이 나중에 공시·정정돼도 과거 기간까지 다시 계산하기 위해 받는다.
export async function fetchSnapshot(
  symbol: string,
  reportCurrency?: string,
  knownPeriodEnds: { quarterly: string[]; annual: string[] } = { quarterly: [], annual: [] },
): Promise<Snapshot> {
  const incomeKeys = lineKeys(INCOME_LINES);
  const cashKeys = lineKeys(CASHFLOW_LINES);
  const balanceKeys = [...lineKeys(BALANCE_LINES), ...lineKeys(SHARES_LINES)];
  const [qs, yIncomeQ, yIncomeA, yCashQ, yCashA, yBalanceQ, yBalanceA, priceHistory, extras, naver] = await Promise.all([
    fetchSummary(symbol),
    fetchStatement(symbol, "quarterly", "financials", incomeKeys),
    fetchStatement(symbol, "annual", "financials", incomeKeys),
    fetchStatement(symbol, "quarterly", "cash-flow", cashKeys),
    fetchStatement(symbol, "annual", "cash-flow", cashKeys),
    fetchStatement(symbol, "quarterly", "balance-sheet", balanceKeys),
    fetchStatement(symbol, "annual", "balance-sheet", balanceKeys),
    fetchPriceHistory(symbol),
    fetchEarningsExtras(symbol),
    // 미국 외 상장 종목은 네이버 증권 값으로 PER·시가총액을 보완한다
    symbol.includes(".") ? fetchNaverValuation(symbol) : Promise.resolve(null),
  ]);

  // 미국 상장·달러 공시 기업은 SEC 공시(1차 자료)를 쓰고, 그 외에는 Yahoo 데이터를 쓴다
  const usFiler =
    !symbol.includes(".") && qs.price?.currency === "USD" && (qs.financialData?.financialCurrency ?? "USD") === "USD";
  const sec = usFiler ? await fetchSecStatements(symbol).catch(() => null) : null;
  if (sec && priceHistory?.splits.length) {
    // 주식분할 전 기간 EPS를 지금 주식 수 기준으로 맞춘다(Yahoo 주가는 분할을 반영한 값이다)
    const cap = num(qs.price?.marketCap);
    const lastPrice = num(qs.price?.regularMarketPrice);
    const shares = cap && lastPrice ? cap / lastPrice : null;
    normalizeSplitEps(sec.income.quarterly, priceHistory.splits, shares);
    normalizeSplitEps(sec.income.annual, priceHistory.splits, shares);
  }
  // 한국 상장 기업은 DART 전자공시를 쓴다
  const koreanCode = /^(\d{6})\.(KS|KQ)$/.exec(symbol)?.[1];
  const dart = koreanCode ? await fetchDartStatements(koreanCode).catch(() => null) : null;
  const primary = sec ?? dart;
  if (primary) {
    // 공시 데이터에 주식 수가 없는 기간은 Yahoo 값으로 채운다
    for (const [rows, yahooRows] of [
      [primary.balance.quarterly, yBalanceQ],
      [primary.balance.annual, yBalanceA],
    ] as const) {
      const yahooByMonth = new Map(yahooRows.map((r) => [r.date.slice(0, 7), r.values]));
      for (const row of rows) {
        const fallback = yahooByMonth.get(row.date.slice(0, 7));
        row.values.shareIssued ??= fallback?.shareIssued ?? null;
        row.values.ordinarySharesNumber ??= fallback?.ordinarySharesNumber ?? null;
      }
    }
  }
  const chart = ((qs as { earnings?: { financialsChart?: { quarterly?: ChartQuarter[] } } }).earnings?.financialsChart?.quarterly ?? []);
  const incomeFromSummary = !primary && yIncomeQ.length === 0 ? summaryIncomeRows(chart, incomeKeys) : [];
  const yahooProvisional = primary || incomeFromSummary.length ? null : yahooProvisionalRow(chart, yIncomeQ);
  const incomeQ =
    primary?.income.quarterly ??
    (incomeFromSummary.length ? incomeFromSummary : yahooProvisional ? [...yIncomeQ, yahooProvisional] : yIncomeQ);
  const incomeA = primary?.income.annual ?? yIncomeA;
  const cashQ = primary?.cashflow.quarterly ?? yCashQ;
  const cashA = primary?.cashflow.annual ?? yCashA;
  const balanceQ = primary?.balance.quarterly ?? yBalanceQ;
  const balanceA = primary?.balance.annual ?? yBalanceA;
  // 같은 달의 결산일은 하나로 본다 (출처에 따라 날짜 표기가 조금 다르다)
  const periodEnds = (known: string[], ...statements: StatementRow[][]) => [
    ...new Map([...known, ...statements.flat().map((r) => r.date)].map((d) => [d.slice(0, 7), d])).values(),
  ].sort();

  const { price, summaryDetail: sd, defaultKeyStatistics: ks, financialData: fd } = qs;
  if (num(price?.regularMarketPrice) === null) {
    throw new Error(`시세를 찾을 수 없는 심볼입니다: ${symbol}`);
  }
  const currency = price?.currency ?? "USD";
  const yahooCap = num(price?.marketCap);
  const capFromNaver =
    naver?.marketCap && naver.shares && (yahooCap === null || Math.abs(yahooCap / naver.marketCap - 1) > 0.3) ? naver : null;
  const marketCap = capFromNaver ? capFromNaver.marketCap : yahooCap;
  const targetMeanPrice = num(fd?.targetMeanPrice);
  const lastPrice = num(price?.regularMarketPrice);

  const sourceCurrency = fd?.financialCurrency ?? currency;
  // Yahoo가 PER을 주지 않는 종목(한국 등)은 시가총액 ÷ 최근 4개 분기 순이익으로 계산한다
  const lastFourIncome = incomeQ.slice(-4).map((r) => r.values.netIncome);
  const ttmNetIncome =
    lastFourIncome.length === 4 && lastFourIncome.every((v) => v !== null)
      ? lastFourIncome.reduce<number>((sum, v) => sum + v!, 0)
      : null;
  const fallbackPE =
    marketCap && ttmNetIncome && ttmNetIncome > 0 && currency === sourceCurrency ? marketCap / ttmNetIncome : null;
  const fx = reportCurrency && reportCurrency !== sourceCurrency ? await fetchFx(sourceCurrency, reportCurrency) : null;
  const latestRate = fx?.at(-1)?.rate ?? null;
  const allBalanceLines = [...BALANCE_LINES, ...SHARES_LINES];
  let income: Statement = { quarterly: incomeQ, annual: incomeA };
  let cashflow: Statement = { quarterly: cashQ, annual: cashA };
  let balance: Statement = { quarterly: balanceQ, annual: balanceA };
  if (fx) {
    income = convertStatement(income, INCOME_LINES, fx, "average");
    cashflow = convertStatement(cashflow, CASHFLOW_LINES, fx, "average");
    balance = convertStatement(balance, allBalanceLines, fx, "closing");
  }
  // 최근 4개 분기 잉여현금흐름 합계 (Yahoo의 freeCashflow 값은 기준이 달라 쓰지 않는다).
  // 시가총액과 같은 통화여야 하므로 환산한 뒤의 값을 쓴다. DART 잠정 분기는 현금흐름이 비어 있어 빼고 더한다
  const lastFour = cashflow.quarterly
    .filter((r) => r.date !== dart?.provisional?.date)
    .slice(-4)
    .map((r) => r.values.freeCashFlow);
  const freeCashflow =
    lastFour.length === 4 && lastFour.every((v) => v !== null) && currency === (fx ? reportCurrency : sourceCurrency)
      ? lastFour.reduce<number>((sum, v) => sum + v!, 0)
      : null;
  // PER·Fwd PER·PEG. 한국 종목은 네이버 증권(지배주주 EPS·국내 컨센서스) 기준으로 통일하고,
  // 그 밖의 미국 외 종목은 Yahoo 값이 없을 때만 네이버 값으로 채운다.
  const valuationNotes: string[] = [];
  const multiples = {
    trailingPE: num(sd?.trailingPE) ?? fallbackPE,
    forwardPE: num(sd?.forwardPE) ?? num(ks?.forwardPE),
    pegRatio: num(ks?.pegRatio),
  };
  if (naver) {
    const positive = (v: number | null) => (v !== null && v > 0 ? v : null);
    const per = positive(naver.per);
    const forwardPer = positive(naver.forwardPer);
    if (per !== null && (koreanCode || multiples.trailingPE === null)) {
      multiples.trailingPE = per;
      valuationNotes.push(koreanCode ? "PER: 네이버 증권(지배주주 순이익 기준)" : "PER: 네이버 증권");
    }
    if (forwardPer !== null && (koreanCode || multiples.forwardPE === null)) {
      multiples.forwardPE = forwardPer;
      valuationNotes.push("Fwd PER: 네이버 증권 컨센서스(올해 추정 EPS 기준)");
    } else if (koreanCode && multiples.forwardPE !== null) {
      multiples.forwardPE = null; // 국내 컨센서스가 없으면 기준이 다른 Yahoo 값을 섞지 않는다
    }
    const growth = naver.eps && naver.eps > 0 && naver.forwardEps ? (naver.forwardEps / naver.eps - 1) * 100 : null;
    if (multiples.trailingPE !== null && growth !== null && growth > 0 && (koreanCode || multiples.pegRatio === null)) {
      multiples.pegRatio = multiples.trailingPE / growth;
      valuationNotes.push("PEG: PER ÷ 올해 추정 EPS 증가율(%)로 계산(네이버 증권 EPS·추정EPS)");
    } else if (koreanCode && multiples.pegRatio !== null) {
      multiples.pegRatio = null; // 추정치가 없으면 기준이 다른 Yahoo 값을 섞지 않는다
    }
  }
  // 그래도 Fwd PER이 없는 해외 종목은 Yahoo 애널리스트 평균 추정 EPS(이번 회계연도)로 계산한다(통화가 같을 때만)
  if (!koreanCode && symbol.includes(".") && multiples.forwardPE === null && !fx && currency === sourceCurrency) {
    const thisYear = qs.earningsTrend?.trend?.find((t) => t.period === "0y");
    const eps = num(thisYear?.earningsEstimate?.avg);
    if (eps !== null && eps > 0 && lastPrice) {
      multiples.forwardPE = lastPrice / eps;
      valuationNotes.push("Fwd PER: 현재가 ÷ Yahoo 애널리스트 평균 추정 EPS(이번 회계연도)로 계산");
    }
  }
  if (capFromNaver) valuationNotes.push("시가총액: 네이버 증권(상장주식 수 기준). Yahoo 값이 주식분할을 반영하지 않아 바꿈");

  // Yahoo에 한국 종목 배당이 늦게 올라와, DART 잠정 기간의 0은 무배당이 아니라 아직 모르는 값으로 둔다
  const unknownIfZero = (rows: StatementRow[]) =>
    rows.map((r) => (r.date === dart?.provisional?.date && !r.values.dps ? { ...r, values: { ...r.values, dps: null } } : r));

  // 추정치 매출은 재무제표 통화로 오므로 최신 환율로 맞춘다
  const estimateRevenue = (v: unknown, estimateCurrency: string | null | undefined) => {
    const value = num(v);
    if (value === null || !fx || estimateCurrency === reportCurrency) return value;
    return latestRate === null ? null : value * latestRate;
  };

  return {
    version: SNAPSHOT_VERSION,
    symbol,
    fetchedAt: new Date().toISOString(),
    name: price?.longName ?? price?.shortName ?? symbol,
    exchange: price?.exchangeName ?? null,
    currency,
    financialCurrency: fx ? reportCurrency! : sourceCurrency,
    ...(fx ? { convertedFrom: sourceCurrency } : {}),
    ...(sec?.provisional
      ? { provisional: { ...sec.provisional, kind: "press" as const } }
      : dart?.provisional
        ? { provisional: { ...dart.provisional, kind: "dart" as const } }
        : yahooProvisional
          ? { provisional: { date: yahooProvisional.date, url: `https://finance.yahoo.com/quote/${encodeURIComponent(symbol)}/financials/`, kind: "yahoo" as const } }
          : {}),
    ...(incomeFromSummary.length ? { incomeFromSummary: true } : {}),
    ...(valuationNotes.length ? { valuationNotes } : {}),
    ...(capFromNaver?.shares ? { marketCapShares: capFromNaver.shares } : {}),
    financialsSource: sec
      ? "SEC EDGAR 공시 (10-K · 10-Q)"
      : dart
        ? "DART 전자공시 (사업·반기·분기보고서, 연결)"
        : YAHOO_SOURCE,
    quote: {
      price: lastPrice,
      change: num(price?.regularMarketChange),
      changePercent: num(price?.regularMarketChangePercent),
      time: iso(price?.regularMarketTime),
      marketCap,
      fiftyTwoWeekLow: num(sd?.fiftyTwoWeekLow),
      fiftyTwoWeekHigh: num(sd?.fiftyTwoWeekHigh),
    },
    valuation: {
      ...multiples,
      priceToBook: num(ks?.priceToBook),
      // 시가총액을 네이버 주식 수로 바꿨으면 Yahoo PSR(틀린 시가총액 기준)도 같은 비율로 맞춘다. PBR은 주당 값끼리 나눠 영향이 없다
      priceToSales:
        capFromNaver && yahooCap && num(sd?.priceToSalesTrailing12Months) !== null
          ? num(sd?.priceToSalesTrailing12Months)! * (marketCap! / yahooCap)
          : num(sd?.priceToSalesTrailing12Months),
      evToEbitda: num(ks?.enterpriseToEbitda),
      evToRevenue: num(ks?.enterpriseToRevenue),
      fcfYield: freeCashflow !== null && marketCap ? freeCashflow / marketCap : null,
      returnOnEquity: num(fd?.returnOnEquity),
      returnOnAssets: num(fd?.returnOnAssets),
      grossMargins: num(fd?.grossMargins),
      operatingMargins: num(fd?.operatingMargins),
      profitMargins: num(fd?.profitMargins),
      revenueGrowth: num(fd?.revenueGrowth),
      earningsGrowth: num(fd?.earningsGrowth),
      trailingEps: num(ks?.trailingEps),
      forwardEps: num(ks?.forwardEps),
      dividendYield: num(sd?.dividendYield),
      // Yahoo는 부채비율을 퍼센트 단위(16.97)로 준다
      debtToEquity: num(fd?.debtToEquity) === null ? null : num(fd?.debtToEquity)! / 100,
      beta: num(sd?.beta),
      targetMeanPrice,
      targetUpside: targetMeanPrice !== null && lastPrice ? targetMeanPrice / lastPrice - 1 : null,
      numberOfAnalystOpinions: num(fd?.numberOfAnalystOpinions),
    },
    recommendation: fd?.recommendationKey ?? null,
    nextEarningsDate: iso(qs.calendarEvents?.earnings?.earningsDate?.[0]),
    estimates: (qs.earningsTrend?.trend ?? [])
      .filter((t) => ["0q", "+1q", "0y", "+1y"].includes(t.period))
      .map((t) => ({
        period: t.period,
        endDate: iso(t.endDate),
        epsAvg: num(t.earningsEstimate?.avg),
        epsYearAgo: num(t.earningsEstimate?.yearAgoEps),
        epsGrowth: num(t.earningsEstimate?.growth),
        revenueAvg: estimateRevenue(t.revenueEstimate?.avg, t.revenueEstimate?.revenueCurrency),
        revenueYearAgo: estimateRevenue(t.revenueEstimate?.yearAgoRevenue, t.revenueEstimate?.revenueCurrency),
        revenueGrowth: num(t.revenueEstimate?.growth),
        analysts: num(t.earningsEstimate?.numberOfAnalysts),
      })),
    epsHistory: (qs.earningsHistory?.history ?? [])
      .map((h) => ({
        quarter: iso(h.quarter) ?? "",
        epsActual: num(h.epsActual),
        epsEstimate: num(h.epsEstimate),
        surprisePercent: num(h.surprisePercent),
      }))
      .filter((h) => h.quarter)
      .sort((a, b) => b.quarter.localeCompare(a.quarter)),
    calls: extras.calls,
    nonGaapEps: extras.nonGaapEps,
    income,
    cashflow,
    balance,
    dividend: {
      quarterly: unknownIfZero(dividendRows(periodEnds(knownPeriodEnds.quarterly, incomeQ, balanceQ), 3, priceHistory)),
      annual: unknownIfZero(dividendRows(periodEnds(knownPeriodEnds.annual, incomeA, balanceA), 12, priceHistory)),
    },
  };
}

// 홈 화면용: 여러 종목 시세를 한 번의 요청으로 가져온다
export async function fetchQuotes(symbols: string[]): Promise<Record<string, HomeQuote>> {
  if (symbols.length === 0) return {};
  try {
    const quotes = await yf.quote(symbols);
    return Object.fromEntries(
      quotes.map((q) => [
        q.symbol,
        {
          price: num(q.regularMarketPrice),
          // quote()는 등락률을 퍼센트 단위(1.34)로 준다
          changePercent:
            num(q.regularMarketChangePercent) === null ? null : num(q.regularMarketChangePercent)! / 100,
          marketCap: num(q.marketCap),
          trailingPE: num(q.trailingPE),
          forwardPE: num(q.forwardPE),
          currency: q.currency ?? "USD",
        },
      ]),
    );
  } catch {
    return {};
  }
}

// 종목별 다음 실적발표 일시. 야후가 날짜를 모르는 종목은 빠진다.
export async function fetchEarningsDates(
  symbols: string[],
): Promise<Record<string, { date: string; estimate: boolean }>> {
  if (symbols.length === 0) return {};
  const quotes = await yf.quote(symbols);
  return Object.fromEntries(
    quotes.flatMap((q) =>
      q.earningsTimestampStart
        ? [[q.symbol, { date: q.earningsTimestampStart.toISOString(), estimate: q.isEarningsDateEstimate ?? false }]]
        : [],
    ),
  );
}
