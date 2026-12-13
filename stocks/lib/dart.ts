import "server-only";
import JSZip from "jszip";
import { parseProvisional, type ProvisionalColumn, type ProvisionalReport } from "./dartProvisional";
import { getDoc, setDoc } from "./store";
import type { Statement, StatementRow } from "./types";

// 금융감독원 전자공시(OpenDART)의 사업·반기·분기보고서에서 연결 재무제표를 만든다.
// 정기보고서가 아직 없는 최신 분기는 영업(잠정)실적 공시에서 읽어 잠정치로 덧붙인다.
// 12월 결산 법인만 지원한다. DART_API_KEY가 없으면 null을 돌려준다.

const API = "https://opendart.fss.or.kr/api";
const YEARS_BACK = 6;
const CONCURRENCY = 8;

// 보고서 코드와 그 보고서의 결산월
const REPORTS = [
  { code: "11013", monthEnd: "03-31", quarter: 1 },
  { code: "11012", monthEnd: "06-30", quarter: 2 },
  { code: "11014", monthEnd: "09-30", quarter: 3 },
  { code: "11011", monthEnd: "12-31", quarter: 4 },
] as const;

type Account = {
  sj_div: string; // BS, IS, CIS, CF
  account_id: string;
  account_nm: string;
  thstrm_amount?: string; // 손익: 해당 분기 3개월, 현금흐름: 누적, 재무상태: 기말
  thstrm_add_amount?: string; // 손익의 누적 금액
};
type ShareRow = { se: string; istc_totqy?: string; distb_stock_co?: string };
type DartResponse<T> = { status: string; message?: string; list?: T[] };
type Num = number | null;

export async function dartList<T>(path: string, params: Record<string, string>): Promise<T[]> {
  const query = new URLSearchParams({ crtfc_key: process.env.DART_API_KEY!, ...params });
  const res = await fetch(`${API}/${path}?${query}`, { cache: "no-store" });
  if (!res.ok) return [];
  const body = (await res.json()) as DartResponse<T>;
  return body.status === "000" ? (body.list ?? []) : []; // 013 = 해당 보고서 없음
}

// 공시 원문(XML)을 글자로 받는다
export async function fetchDartDocument(rceptNo: string): Promise<string> {
  const res = await fetch(`${API}/document.xml?crtfc_key=${process.env.DART_API_KEY}&rcept_no=${rceptNo}`, {
    cache: "no-store",
  });
  const zip = await JSZip.loadAsync(await res.arrayBuffer());
  const bytes = await Object.values(zip.files)[0].async("uint8array");
  // 문서 머리말은 euc-kr이라고 적혀 있어도 실제로는 UTF-8인 경우가 있어, UTF-8로 먼저 읽어 본다
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return new TextDecoder("euc-kr").decode(bytes);
  }
}

// 종목코드 → DART 고유번호. 전체 목록 파일이 30MB라 찾은 결과를 저장해 둔다.
export async function findCorpCode(stockCode: string): Promise<string | null> {
  const cacheKey = `dart:corp:${stockCode}`;
  const cached = await getDoc<string>(cacheKey);
  if (cached) return cached;

  const res = await fetch(`${API}/corpCode.xml?crtfc_key=${process.env.DART_API_KEY}`, { cache: "no-store" });
  if (!res.ok) return null;
  const zip = await JSZip.loadAsync(await res.arrayBuffer());
  const xml = await Object.values(zip.files)[0].async("string");
  const at = xml.indexOf(`<stock_code>${stockCode}</stock_code>`);
  if (at < 0) return null;
  const corpCode = xml.slice(xml.lastIndexOf("<corp_code>", at) + 11, xml.lastIndexOf("</corp_code>", at));
  await setDoc(cacheKey, corpCode);
  return corpCode;
}

async function inBatches<T, R>(items: T[], run: (item: T) => Promise<R>): Promise<R[]> {
  const out: R[] = [];
  for (let i = 0; i < items.length; i += CONCURRENCY) {
    out.push(...(await Promise.all(items.slice(i, i + CONCURRENCY).map(run))));
  }
  return out;
}

const parse = (text: string | undefined): Num => {
  if (!text || text === "-") return null;
  const value = Number(text.replaceAll(",", ""));
  return Number.isFinite(value) ? value : null;
};

// 표준계정코드로 찾고, 코드를 쓰지 않은 회사는 계정명으로 찾는다
type Lookup = { ids: string[]; names?: RegExp };
const INCOME: Record<string, Lookup> = {
  totalRevenue: { ids: ["ifrs-full_Revenue"], names: /^(매출액|수익\(매출액\)|영업수익|매출)$/ },
  costOfRevenue: { ids: ["ifrs-full_CostOfSales"], names: /^매출원가$/ },
  grossProfit: { ids: ["ifrs-full_GrossProfit"], names: /^매출총이익/ },
  sellingGeneralAndAdministration: {
    ids: ["dart_TotalSellingGeneralAdministrativeExpenses"],
    names: /^판매비와\s?관리비$/,
  },
  operatingIncome: { ids: ["dart_OperatingIncomeLoss"], names: /^영업이익(\(손실\))?$/ },
  pretaxIncome: { ids: ["ifrs-full_ProfitLossBeforeTax"], names: /^법인세비용차감전/ },
  netIncome: { ids: ["ifrs-full_ProfitLoss"], names: /^(당기|분기|반기)순이익(\(손실\))?$/ },
  dilutedEPS: {
    ids: ["ifrs-full_DilutedEarningsLossPerShare", "ifrs-full_BasicEarningsLossPerShare"],
    names: /희석주당(순)?이익/,
  },
};
const CASHFLOW: Record<string, Lookup> = {
  operatingCashFlow: { ids: ["ifrs-full_CashFlowsFromUsedInOperatingActivities"], names: /^영업활동.*현금흐름$/ },
  investingCashFlow: { ids: ["ifrs-full_CashFlowsFromUsedInInvestingActivities"], names: /^투자활동.*현금흐름$/ },
  financingCashFlow: { ids: ["ifrs-full_CashFlowsFromUsedInFinancingActivities"], names: /^재무활동.*현금흐름$/ },
  capex: {
    ids: ["ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],
    names: /^유형자산의?\s?취득$/,
  },
  buyback: { ids: ["dart_AcquisitionOfTreasuryShares"], names: /^자기주식의?\s?취득$/ },
  dividends: { ids: ["ifrs-full_DividendsPaidClassifiedAsFinancingActivities"], names: /^배당금의?\s?지급$/ },
};
const END_CASH: Lookup = { ids: ["dart_CashAndCashEquivalentsAtEndOfPeriodCf"], names: /말의?\s?현금및현금성자산$/ };
const BALANCE: Record<string, Lookup> = {
  totalAssets: { ids: ["ifrs-full_Assets"], names: /^자산총계$/ },
  currentAssets: { ids: ["ifrs-full_CurrentAssets"], names: /^유동자산$/ },
  inventory: { ids: ["ifrs-full_Inventories"], names: /^재고자산$/ },
  totalNonCurrentAssets: { ids: ["ifrs-full_NoncurrentAssets"], names: /^비유동자산$/ },
  totalLiabilitiesNetMinorityInterest: { ids: ["ifrs-full_Liabilities"], names: /^부채총계$/ },
  currentLiabilities: { ids: ["ifrs-full_CurrentLiabilities"], names: /^유동부채$/ },
  totalNonCurrentLiabilitiesNetMinorityInterest: { ids: ["ifrs-full_NoncurrentLiabilities"], names: /^비유동부채$/ },
  totalEquityGrossMinorityInterest: { ids: ["ifrs-full_Equity"], names: /^자본총계$/ },
};

function find(accounts: Account[], statements: string[], lookup: Lookup): Account | undefined {
  for (const sj of statements) {
    const rows = accounts.filter((a) => a.sj_div === sj);
    for (const id of lookup.ids) {
      const hit = rows.find((a) => a.account_id === id);
      if (hit) return hit;
    }
    const byName = lookup.names && rows.find((a) => lookup.names!.test(a.account_nm.trim()));
    if (byName) return byName;
  }
  return undefined;
}

const sub = (a: Num, b: Num): Num => (a === null || b === null ? null : a - b);
const add = (a: Num, b: Num): Num => (a === null || b === null ? null : a + b);
const outflow = (v: Num): Num => (v === null ? null : -Math.abs(v));

type Report = { year: number; quarter: number; date: string; accounts: Account[]; shares: ShareRow[] };
type Disclosure = { report_nm: string; rcept_no: string; rcept_dt: string };
export type Provisional = { date: string; url: string };
type Statements = { income: Statement; cashflow: Statement; balance: Statement };

// 실적은 발표했지만 정기보고서가 아직 제출되지 않은 분기를 영업(잠정)실적 공시에서 읽어 잠정치로 덧붙인다.
// 저장하지 않고 받을 때마다 다시 만들므로, 정기보고서가 제출되면 그 분기는 자동으로 확정치로 바뀐다.
async function addProvisionalQuarter(corpCode: string, { income, cashflow, balance }: Statements): Promise<Provisional | undefined> {
  const last = income.quarterly.at(-1);
  const knownRevenue = last?.values.totalRevenue;
  if (!last || !knownRevenue) return undefined;
  const end = new Date(`${last.date}T00:00:00Z`);
  end.setUTCMonth(end.getUTCMonth() + 4, 0); // 석 달 뒤의 월말
  const periodEnd = end.toISOString().slice(0, 10);
  const periodStart = new Date(Date.UTC(end.getUTCFullYear(), end.getUTCMonth() - 2, 1)).toISOString().slice(0, 10);
  const today = new Date(Date.now() + 9 * 3_600_000).toISOString().slice(0, 10); // 한국 날짜
  if (today <= periodEnd) return undefined;

  // 정기보고서 제출 기한(분기 끝 후 45~90일) 안의 공시만 본다. 다음 분기 공시가 섞이면 읽는 건수 제한에 밀려날 수 있다
  const until = new Date(end);
  until.setUTCMonth(until.getUTCMonth() + 3);
  const lastDay = [today, until.toISOString().slice(0, 10)].sort()[0];
  const compact = (date: string) => date.replaceAll("-", "");
  const filings = (
    await dartList<Disclosure>("list.json", {
      corp_code: corpCode,
      bgn_de: compact(periodEnd),
      end_de: compact(lastDay),
      pblntf_detail_ty: "I002", // 공정공시
      page_count: "100",
    })
  )
    .filter((f) => /영업\(잠정\)실적/.test(f.report_nm))
    // 연결 기준을 먼저, 같은 기준이면 최신 공시를 먼저 본다
    .sort((a, b) => Number(b.report_nm.includes("연결")) - Number(a.report_nm.includes("연결")) || b.rcept_no.localeCompare(a.rcept_no))
    .slice(0, 6);

  // 삼성전자처럼 매출·영업이익만 먼저 공시하고 나중에 전체를 내는 회사가 있어, 항목이 가장 많이 찬 공시를 쓴다
  let best: { filing: Disclosure; report: ProvisionalReport; filled: number } | null = null;
  for (const filing of filings) {
    const report = parseProvisional(await fetchDartDocument(filing.rcept_no).catch(() => ""));
    if (!report || report.periodStart !== periodStart || report.periodEnd !== periodEnd) continue; // 연간 합계만 적은 공시는 쓰지 않는다
    // 함께 실린 직전 분기 매출로 공시를 검증한다. 연결 공시는 전기 실적이 재작성됐어도 반영하고 단위 오류만 거른다.
    // 제목에 연결이 없는 공시는 별도 기준일 수 있어 정기보고서(연결)와 거의 같을 때만 쓴다
    const previousRevenue = report.previous.totalRevenue;
    const tolerance = filing.report_nm.includes("연결") ? 0.3 : 0.01;
    if (previousRevenue === null || Math.abs(previousRevenue / knownRevenue - 1) > tolerance) continue;
    const filled = Object.values(report.current).filter((v) => v !== null).length;
    if (!best || filled > best.filled) best = { filing, report, filled };
  }
  if (!best) return undefined;

  // 잠정 공시에는 EPS가 없어, 지배주주 순이익을 직전 분기 주식 수(지배주주 순이익 ÷ EPS)로 나눈다. EPS가 너무 작으면 반올림 오차가 커서 비운다
  const { current, previous, yearToDate } = best.report;
  const owners = (column: ProvisionalColumn) => column.ownersNetIncome ?? column.netIncome;
  const lastEps = last.values.dilutedEPS;
  const previousOwners = owners(previous);
  const shares = lastEps && Math.abs(lastEps) >= 10 && previousOwners ? previousOwners / lastEps : null;
  const currentOwners = owners(current);
  const blank = (row: StatementRow) => Object.fromEntries(Object.keys(row.values).map((key) => [key, null]));
  const incomeValues = (column: ProvisionalColumn, dilutedEPS: number | null) => ({
    totalRevenue: column.totalRevenue,
    operatingIncome: column.operatingIncome,
    pretaxIncome: column.pretaxIncome,
    netIncome: column.netIncome,
    dilutedEPS,
  });
  income.quarterly.push({
    date: periodEnd,
    values: { ...blank(last), ...incomeValues(current, currentOwners !== null && shares && shares > 0 ? currentOwners / shares : null) },
  });
  // 현금흐름·재무상태는 정기보고서가 나와야 안다
  cashflow.quarterly.push({ date: periodEnd, values: blank(cashflow.quarterly.at(-1) ?? last) });
  balance.quarterly.push({ date: periodEnd, values: blank(balance.quarterly.at(-1) ?? last) });

  // 4분기 공시의 누계는 연간 실적이다. 연간 EPS는 네 분기 EPS의 합으로 둔다
  if (periodEnd.endsWith("-12-31") && yearToDate.totalRevenue !== null) {
    const year = income.quarterly.filter((r) => r.date.startsWith(periodEnd.slice(0, 4)));
    const eps = year.map((r) => r.values.dilutedEPS);
    const annualEps = year.length === 4 && eps.every((v) => v != null) ? eps.reduce<number>((sum, v) => sum + v!, 0) : null;
    income.annual.push({ date: periodEnd, values: { ...blank(income.annual.at(-1) ?? last), ...incomeValues(yearToDate, annualEps) } });
    cashflow.annual.push({ date: periodEnd, values: blank(cashflow.annual.at(-1) ?? last) });
    balance.annual.push({ date: periodEnd, values: blank(balance.annual.at(-1) ?? last) });
  }
  return { date: periodEnd, url: `https://dart.fss.or.kr/dsaf001/main.do?rcpNo=${best.filing.rcept_no}` };
}

export async function fetchDartStatements(
  stockCode: string,
): Promise<{ income: Statement; cashflow: Statement; balance: Statement; provisional?: Provisional } | null> {
  if (!process.env.DART_API_KEY) return null;
  const corpCode = await findCorpCode(stockCode);
  if (!corpCode) return null;

  const thisYear = new Date().getUTCFullYear();
  const requests = [];
  for (let year = thisYear - YEARS_BACK; year <= thisYear; year++) {
    for (const report of REPORTS) requests.push({ year, report });
  }
  const reports: Report[] = (
    await inBatches(requests, async ({ year, report }) => {
      const params = { corp_code: corpCode, bsns_year: String(year), reprt_code: report.code };
      const [accounts, shares] = await Promise.all([
        dartList<Account>("fnlttSinglAcntAll.json", { ...params, fs_div: "CFS" }),
        dartList<ShareRow>("stockTotqySttus.json", params),
      ]);
      return { year, quarter: report.quarter, date: `${year}-${report.monthEnd}`, accounts, shares };
    })
  ).filter((r) => r.accounts.length > 0);
  if (reports.length < 4) return null;

  const byPeriod = new Map(reports.map((r) => [`${r.year}Q${r.quarter}`, r]));
  const incomeOf = (r: Report, lookup: Lookup) => find(r.accounts, ["IS", "CIS"], lookup);
  const cashOf = (r: Report, lookup: Lookup) => parse(find(r.accounts, ["CF"], lookup)?.thstrm_amount);

  // 손익: 분기보고서는 3개월 금액을 주고, 4분기는 연간에서 3분기 누적을 뺀다
  const incomeQuarter = (r: Report, lookup: Lookup): Num => {
    const current = parse(incomeOf(r, lookup)?.thstrm_amount);
    if (r.quarter < 4) return current;
    const q3 = byPeriod.get(`${r.year}Q3`);
    const q3Account = q3 && incomeOf(q3, lookup);
    return sub(current, parse(q3Account?.thstrm_add_amount ?? q3Account?.thstrm_amount));
  };
  // 현금흐름: 보고서마다 연초부터 누적이므로 직전 분기 누적을 뺀다
  const cashQuarter = (r: Report, lookup: Lookup): Num => {
    const current = cashOf(r, lookup);
    if (r.quarter === 1) return current;
    const previous = byPeriod.get(`${r.year}Q${r.quarter - 1}`);
    return previous ? sub(current, cashOf(previous, lookup)) : null;
  };

  const incomeRow = (r: Report, value: (lookup: Lookup) => Num): StatementRow => {
    const values = Object.fromEntries(Object.entries(INCOME).map(([key, lookup]) => [key, value(lookup)]));
    return { date: r.date, values: { ...values, researchAndDevelopment: null, EBITDA: null } };
  };
  const cashRow = (r: Report, value: (lookup: Lookup) => Num): StatementRow => {
    const operatingCashFlow = value(CASHFLOW.operatingCashFlow);
    const capitalExpenditure = outflow(value(CASHFLOW.capex));
    return {
      date: r.date,
      values: {
        operatingCashFlow,
        capitalExpenditure,
        freeCashFlow: add(operatingCashFlow, capitalExpenditure),
        investingCashFlow: value(CASHFLOW.investingCashFlow),
        financingCashFlow: value(CASHFLOW.financingCashFlow),
        stockBasedCompensation: null,
        repurchaseOfCapitalStock: outflow(value(CASHFLOW.buyback)),
        cashDividendsPaid: outflow(value(CASHFLOW.dividends)),
        endCashPosition: cashOf(r, END_CASH),
      },
    };
  };
  const balanceRow = (r: Report): StatementRow => {
    const common = r.shares.find((s) => s.se.includes("보통주"));
    return {
      date: r.date,
      values: {
        ...Object.fromEntries(
          Object.entries(BALANCE).map(([key, lookup]) => [
            key,
            parse(find(r.accounts, ["BS"], lookup)?.thstrm_amount),
          ]),
        ),
        shareIssued: parse(common?.istc_totqy),
        ordinarySharesNumber: parse(common?.distb_stock_co),
      },
    };
  };

  const sorted = [...reports].sort((a, b) => a.date.localeCompare(b.date));
  const annual = sorted.filter((r) => r.quarter === 4);
  const statements: Statements = {
    income: {
      quarterly: sorted.map((r) => incomeRow(r, (lookup) => incomeQuarter(r, lookup))),
      annual: annual.map((r) => incomeRow(r, (lookup) => parse(incomeOf(r, lookup)?.thstrm_amount))),
    },
    cashflow: {
      quarterly: sorted.map((r) => cashRow(r, (lookup) => cashQuarter(r, lookup))),
      annual: annual.map((r) => cashRow(r, (lookup) => cashOf(r, lookup))),
    },
    balance: { quarterly: sorted.map(balanceRow), annual: annual.map(balanceRow) },
  };
  const provisional = await addProvisionalQuarter(corpCode, statements).catch(() => undefined);
  return { ...statements, provisional };
}
