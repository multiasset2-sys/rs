import "server-only";
import { parsePressRelease } from "./pressRelease";
import type { Statement, StatementRow } from "./types";

// SEC EDGAR의 XBRL 공시 데이터(10-K·10-Q)에서 재무제표를 만든다.
// US GAAP·달러로 공시하는 기업만 지원하고, 그 외(20-F 제출 기업 등)는 null을 돌려준다.

// SEC는 연락처가 담긴 User-Agent를 권장한다. 예: SEC_USER_AGENT="홍길동 hong@example.com"
const USER_AGENT = process.env.SEC_USER_AGENT || "stock-tracker/0.1 personal research tool";
const SINCE = "2014-01-01";

type Fact = { start?: string; end: string; val: number; filed: string; accn: string; form: string };
type CompanyFacts = { facts: Record<string, Record<string, { units: Record<string, Fact[]> }>> };
type Series = { quarterly: Map<string, number>; annual: Map<string, number> };
type TickerSearch = { hits: { hits: { _id: string; _source: { tickers?: string } }[] } };

// 공시 원문(www.sec.gov)은 연락처를 밝힌 요청만 받는다
export const SEC_DOCUMENTS_AVAILABLE = USER_AGENT.includes("@");

export async function secText(url: string): Promise<string | null> {
  if (!SEC_DOCUMENTS_AVAILABLE) return null;
  const res = await fetch(url, { headers: { "User-Agent": USER_AGENT }, cache: "no-store" });
  return res.ok ? res.text() : null;
}

export async function secJson<T>(url: string): Promise<T | null> {
  const res = await fetch(url, { headers: { "User-Agent": USER_AGENT }, cache: "no-store" });
  return res.ok ? ((await res.json()) as T) : null;
}

export async function findCik(symbol: string): Promise<string | null> {
  const data = await secJson<TickerSearch>(
    `https://efts.sec.gov/LATEST/search-index?keysTyped=${encodeURIComponent(symbol)}`,
  );
  const hit = data?.hits.hits.find((h) => (h._source.tickers ?? "").split(/[,\s]+/).includes(symbol));
  return hit ? hit._id.padStart(10, "0") : null;
}

const days = (from: string, to: string) => (Date.parse(to) - Date.parse(from)) / 86_400_000;
const isQuarterSpan = (span: number) => span >= 75 && span <= 105;
const isYearSpan = (span: number) => span >= 350 && span <= 380;

// 52·53주 회계연도는 결산일이 월말 앞뒤로 움직이므로 가까운 월말로 맞춘다 (11월 2일 → 10월 31일)
function monthEnd(date: string): string {
  const d = new Date(`${date}T00:00:00Z`);
  if (d.getUTCDate() <= 10) d.setUTCDate(0);
  else d.setUTCMonth(d.getUTCMonth() + 1, 0);
  return d.toISOString().slice(0, 10);
}

function rawFacts(cf: CompanyFacts, concept: string, unit: string, taxonomy = "us-gaap"): Fact[] {
  return cf.facts[taxonomy]?.[concept]?.units[unit] ?? [];
}

// 같은 기간이 여러 공시에 실리면 가장 나중에 제출된 값(정정·분할 반영)을 쓴다
function latestFacts(cf: CompanyFacts, concept: string, unit: string): Fact[] {
  const byPeriod = new Map<string, Fact>();
  for (const fact of rawFacts(cf, concept, unit)) {
    const key = `${fact.start ?? ""}|${fact.end}`;
    const prev = byPeriod.get(key);
    if (!prev || fact.filed >= prev.filed) byPeriod.set(key, fact);
  }
  return [...byPeriod.values()];
}

// 기간 항목(손익·현금흐름). 앞에 적은 태그를 우선하고, 없는 기간만 다음 태그로 채운다.
// 10-Q는 누적(6·9개월) 값만 싣는 항목이 많고 4분기는 따로 공시하지 않으므로, 누적 값의 차이로 분기 값을 구한다.
function flowSeries(cf: CompanyFacts, concepts: string[], unit = "USD"): Series {
  const out: Series = { quarterly: new Map(), annual: new Map() };
  for (const concept of concepts) {
    const facts = latestFacts(cf, concept, unit).filter((f) => f.start);
    // 분기마다 최근 12개월 값을 함께 공시하는 기업이 있어, 연간은 연차보고서(10-K 등)에 실린 기간만 인정한다
    const fiscalYears = new Set(
      rawFacts(cf, concept, unit)
        .filter((f) => /^(10-K|20-F|40-F)/.test(f.form))
        .map((f) => `${f.start}|${f.end}`),
    );
    for (const fact of facts) {
      const span = days(fact.start!, fact.end);
      const key = monthEnd(fact.end);
      if (isYearSpan(span) && fiscalYears.has(`${fact.start}|${fact.end}`) && !out.annual.has(key)) {
        out.annual.set(key, fact.val);
      }
      if (isQuarterSpan(span) && !out.quarterly.has(key)) out.quarterly.set(key, fact.val);
    }
    for (const fact of facts) {
      const key = monthEnd(fact.end);
      if (days(fact.start!, fact.end) < 150 || out.quarterly.has(key)) continue;
      const prior = facts.find((p) => p.start === fact.start && isQuarterSpan(days(p.end, fact.end)));
      // 부동소수 오차(1.7600000000000002)를 없앤다
      if (prior) out.quarterly.set(key, Number((fact.val - prior.val).toFixed(6)));
    }
  }
  return out;
}

// 4분기 EPS는 연간 EPS − 1~3분기 누적 EPS로 구하는데, 상장·증자로 주식 수가 크게 바뀐 해에는 이 차이가 실제 4분기 EPS와 다르다
// (코어위브 2025년 4분기: 차이로는 -0.94, 공시는 -0.89). 그런 해만 연간·누적 가중평균 주식 수로 4분기 주식 수를 구해 4분기 보통주 순이익을 나눈다.
// 주식 수 변화가 작은 해는 그대로 둔다. 누적과 연간의 손익 부호가 다르면 희석 주식 수 기준이 달라(적자면 희석 제외) 이 계산이 틀리므로 역시 그대로 둔다.
function fixDerivedQ4Eps(cf: CompanyFacts, eps: Series, netToCommon: Series): void {
  const shares = latestFacts(cf, "WeightedAverageNumberOfDilutedSharesOutstanding", "shares").filter((f) => f.start);
  for (const year of shares.filter((f) => isYearSpan(days(f.start!, f.end)))) {
    const ytd = shares.find((f) => f.start === year.start && days(f.start!, f.end) >= 150 && isQuarterSpan(days(f.end, year.end)));
    const q3 = ytd && shares.find((f) => f.end === ytd.end && isQuarterSpan(days(f.start!, f.end)));
    if (!ytd || !q3) continue;
    const yearDays = days(year.start!, year.end);
    const ytdDays = days(ytd.start!, ytd.end);
    const q4Shares = (year.val * yearDays - ytd.val * ytdDays) / (yearDays - ytdDays);
    const key = monthEnd(year.end);
    const net = netToCommon.quarterly.get(key);
    const annualNet = netToCommon.annual.get(key);
    const derived = eps.quarterly.get(key);
    if (net == null || annualNet == null || derived == null) continue;
    if (Math.abs(year.val / ytd.val - 1) <= 0.05) continue;
    if (Math.sign(annualNet) !== Math.sign(annualNet - net)) continue;
    // 주식 수 계산이 어긋났으면(태그 누락 등) 건드리지 않는다
    if (q4Shares < q3.val * 0.5 || q4Shares > q3.val * 2) continue;
    eps.quarterly.set(key, Number((net / q4Shares).toFixed(2)));
  }
}

// 시점 항목(대차대조표)
function instantSeries(cf: CompanyFacts, concepts: string[], unit = "USD"): Map<string, number> {
  const out = new Map<string, number>();
  for (const concept of concepts) {
    for (const fact of latestFacts(cf, concept, unit)) {
      const key = monthEnd(fact.end);
      if (!fact.start && !out.has(key)) out.set(key, fact.val);
    }
  }
  return out;
}

// 표지에 적힌 발행주식 수(공시 직전 기준)를 그 공시의 결산일에 붙인다
function coverShares(cf: CompanyFacts): Map<string, number> {
  const periodEndOfFiling = new Map<string, string>();
  for (const fact of rawFacts(cf, "Assets", "USD")) {
    const prev = periodEndOfFiling.get(fact.accn);
    if (!prev || fact.end > prev) periodEndOfFiling.set(fact.accn, fact.end);
  }
  const out = new Map<string, number>();
  const facts = rawFacts(cf, "EntityCommonStockSharesOutstanding", "shares", "dei");
  for (const fact of [...facts].sort((a, b) => a.filed.localeCompare(b.filed))) {
    const end = periodEndOfFiling.get(fact.accn);
    if (end) out.set(monthEnd(end), fact.val);
  }
  return out;
}

type Submissions = {
  filings: { recent: { form: string[]; filingDate: string[]; items: string[]; accessionNumber: string[]; primaryDocument: string[] } };
};
type FilingIndex = { directory: { item: { name: string }[] } };
export type Provisional = { date: string; url: string };

// 실적은 발표했지만 10-Q·10-K가 아직 제출되지 않은 분기를 보도자료(8-K 첨부)에서 읽어 잠정치로 덧붙인다
async function addProvisionalQuarter(
  cik: string,
  income: StatementRow[],
  cashflow: StatementRow[],
  balance: StatementRow[],
): Promise<Provisional | undefined> {
  const last = income.at(-1);
  if (!last || !SEC_DOCUMENTS_AVAILABLE) return undefined;
  const recent = (await secJson<Submissions>(`https://data.sec.gov/submissions/CIK${cik}.json`))?.filings.recent;
  if (!recent) return undefined;

  const nextEnd = new Date(`${last.date.slice(0, 10)}T00:00:00Z`);
  nextEnd.setUTCMonth(nextEnd.getUTCMonth() + 4, 0); // 석 달 뒤의 월말
  const periodEnd = nextEnd.toISOString().slice(0, 10);
  const release = recent.form.findIndex((form, i) => form === "8-K" && recent.items[i].split(",").includes("2.02"));
  const periodic = recent.form.findIndex((form) => /^10-[QK]/.test(form));
  // 보도자료가 새 분기가 끝난 뒤에 나왔고, 그 뒤에 정기보고서가 아직 없을 때만
  if (release < 0 || recent.filingDate[release] <= periodEnd.slice(0, 8) + "01") return undefined;
  if (periodic >= 0 && recent.filingDate[periodic] >= recent.filingDate[release]) return undefined;

  const folder = `https://www.sec.gov/Archives/edgar/data/${Number(cik)}/${recent.accessionNumber[release].replaceAll("-", "")}/`;
  const index = await secJson<FilingIndex>(`${folder}index.json`).catch(() => null);
  const exhibits = (index?.directory.item ?? [])
    .map((item) => item.name)
    .filter((name) => /\.html?$/i.test(name) && name !== recent.primaryDocument[release] && !/index|^R\d/i.test(name))
    .sort((a, b) => Number(/99|press|earn|release/i.test(b)) - Number(/99|press|earn|release/i.test(a)));

  const known = (rows: StatementRow[], key: string) =>
    rows.slice(-6).flatMap((r) => (r.values[key] != null ? [r.values[key]!] : []));
  for (const name of exhibits.slice(0, 4)) {
    const html = await secText(folder + name);
    if (!html) continue;
    const parsed = parsePressRelease(html, known(income, "totalRevenue"), known(balance, "totalAssets"));
    if (!parsed.income) continue;
    const blank = (row: StatementRow) => Object.fromEntries(Object.keys(row.values).map((key) => [key, null]));
    income.push({ date: periodEnd, values: { ...blank(last), ...parsed.income } });
    cashflow.push({ date: periodEnd, values: blank(cashflow.at(-1) ?? last) }); // 현금흐름은 정기보고서가 나와야 분기 값을 알 수 있다
    balance.push({ date: periodEnd, values: { ...blank(balance.at(-1) ?? last), ...parsed.balance } });
    return { date: periodEnd, url: folder + name };
  }
  return undefined;
}

type Num = number | null;
const add = (a: Num, b: Num): Num => (a === null || b === null ? null : a + b);
const sub = (a: Num, b: Num): Num => (a === null || b === null ? null : a - b);
const neg = (a: Num): Num => (a === null ? null : -a);

const CONTINUING = (name: string) => [name, `${name}ContinuingOperations`];

export async function fetchSecStatements(
  symbol: string,
): Promise<{ income: Statement; cashflow: Statement; balance: Statement; provisional?: Provisional } | null> {
  const cik = await findCik(symbol);
  const cf = cik && (await secJson<CompanyFacts>(`https://data.sec.gov/api/xbrl/companyfacts/CIK${cik}.json`));
  if (!cf) return null;

  const flow = (...concepts: string[]) => flowSeries(cf, concepts);
  const instant = (...concepts: string[]) => instantSeries(cf, concepts);

  const revenue = flow(
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
  );
  const netIncome = flow("NetIncomeLoss", "ProfitLoss");
  if (netIncome.quarterly.size < 4 || revenue.annual.size === 0) return null;

  const f = {
    revenue,
    netIncome,
    cost: flow("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"),
    gross: flow("GrossProfit"),
    rnd: flow("ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"),
    sga: flow("SellingGeneralAndAdministrativeExpense"),
    selling: flow("SellingAndMarketingExpense", "MarketingExpense"),
    general: flow("GeneralAndAdministrativeExpense"),
    operating: flow("OperatingIncomeLoss"),
    // 증권사처럼 매출원가 구분 없이 "영업비용 합계"만 공시하는 회사의 영업이익 계산용
    totalOpex: flow("OperatingExpenses", "CostsAndExpenses"),
    tax: flow("IncomeTaxExpenseBenefit"),
    // 일회성 항목 각주용 (표에는 나오지 않는다)
    restructuring: flow("RestructuringCharges", "RestructuringCostsAndAssetImpairmentCharges"),
    goodwillImpairment: flow("GoodwillImpairmentLoss"),
    assetImpairment: flow("AssetImpairmentCharges", "ImpairmentOfIntangibleAssetsExcludingGoodwill"),
    investmentGain: flow("GainLossOnInvestments", "EquitySecuritiesFvNiGainLoss"),
    discontinued: flow("IncomeLossFromDiscontinuedOperationsNetOfTax"),
    pretax: flow(
      "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
      "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ),
    eps: flowSeries(cf, ["EarningsPerShareDiluted"], "USD/shares"),
    netToCommon: flow(
      "NetIncomeLossAvailableToCommonStockholdersDiluted",
      "NetIncomeLossAvailableToCommonStockholdersBasic",
      "NetIncomeLoss",
    ),
    operatingCash: flow(...CONTINUING("NetCashProvidedByUsedInOperatingActivities")),
    capex: flow(
      "PaymentsToAcquirePropertyPlantAndEquipment",
      "PaymentsToAcquireProductiveAssets",
      "PaymentsForCapitalImprovements",
    ),
    investingCash: flow(...CONTINUING("NetCashProvidedByUsedInInvestingActivities")),
    financingCash: flow(...CONTINUING("NetCashProvidedByUsedInFinancingActivities")),
    stockComp: flow("ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"),
    buyback: flow("PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"),
    dividends: flow("PaymentsOfDividends", "PaymentsOfDividendsCommonStock", "PaymentsOfOrdinaryDividends"),
  };
  fixDerivedQ4Eps(cf, f.eps, f.netToCommon);
  const b = {
    cash: instant(
      "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
      "CashAndCashEquivalentsAtCarryingValue",
    ),
    assets: instant("Assets"),
    currentAssets: instant("AssetsCurrent"),
    nonCurrentAssets: instant("AssetsNoncurrent"),
    inventory: instant("InventoryNet"),
    liabilities: instant("Liabilities"),
    liabilitiesAndEquity: instant("LiabilitiesAndStockholdersEquity"),
    currentLiabilities: instant("LiabilitiesCurrent"),
    nonCurrentLiabilities: instant("LiabilitiesNoncurrent"),
    equity: instant("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "StockholdersEquity"),
    sharesIssued: instantSeries(cf, ["CommonStockSharesIssued"], "shares"),
    sharesOutstanding: instantSeries(cf, ["CommonStockSharesOutstanding"], "shares"),
    cover: coverShares(cf),
  };

  // 매출원가·매출총이익을 한 번도 공시하지 않은 회사만 영업비용 합계를 총비용으로 본다
  const opexIsTotal = f.cost.annual.size === 0 && f.gross.annual.size === 0;

  const build = (period: "quarterly" | "annual") => {
    const ends = [...new Set([...revenue[period].keys(), ...netIncome[period].keys()])]
      .filter((end) => end >= SINCE)
      .sort();
    const fv = (series: Series, end: string): Num => series[period].get(end) ?? null;
    const iv = (series: Map<string, number>, end: string): Num => series.get(end) ?? null;

    const income: StatementRow[] = ends.map((end) => {
      const totalRevenue = fv(f.revenue, end);
      const grossProfit = fv(f.gross, end);
      const costOfRevenue = fv(f.cost, end) ?? sub(totalRevenue, grossProfit);
      const netIncome = fv(f.netIncome, end);
      return {
        date: end,
        values: {
          totalRevenue,
          costOfRevenue,
          grossProfit: grossProfit ?? sub(totalRevenue, costOfRevenue),
          researchAndDevelopment: fv(f.rnd, end),
          sellingGeneralAndAdministration: fv(f.sga, end) ?? add(fv(f.selling, end), fv(f.general, end)),
          operatingIncome: fv(f.operating, end) ?? (opexIsTotal ? sub(totalRevenue, fv(f.totalOpex, end)) : null),
          EBITDA: null, // 공시 항목이 아니어서(비GAAP) 싣지 않는다
          pretaxIncome: fv(f.pretax, end) ?? add(netIncome, fv(f.tax, end)),
          netIncome,
          dilutedEPS: fv(f.eps, end),
          restructuring: fv(f.restructuring, end),
          // 영업권 손상을 자산 손상에 포함해 함께 공시하는 회사가 있어(인텔 2026년 1분기) 더하지 않고 큰 쪽을 쓴다
          impairment:
            fv(f.goodwillImpairment, end) === null && fv(f.assetImpairment, end) === null
              ? null
              : Math.max(fv(f.goodwillImpairment, end) ?? 0, fv(f.assetImpairment, end) ?? 0),
          investmentGain: fv(f.investmentGain, end),
          discontinued: fv(f.discontinued, end),
        },
      };
    });

    const cashflow: StatementRow[] = ends.map((end) => {
      const operatingCashFlow = fv(f.operatingCash, end);
      const capitalExpenditure = neg(fv(f.capex, end));
      return {
        date: end,
        values: {
          operatingCashFlow,
          capitalExpenditure,
          freeCashFlow: add(operatingCashFlow, capitalExpenditure),
          investingCashFlow: fv(f.investingCash, end),
          financingCashFlow: fv(f.financingCash, end),
          stockBasedCompensation: fv(f.stockComp, end),
          repurchaseOfCapitalStock: neg(fv(f.buyback, end)),
          cashDividendsPaid: neg(fv(f.dividends, end)),
          endCashPosition: iv(b.cash, end),
        },
      };
    });

    const balance: StatementRow[] = ends.map((end) => {
      const totalAssets = iv(b.assets, end);
      const currentAssets = iv(b.currentAssets, end);
      const equity = iv(b.equity, end);
      const liabilities = iv(b.liabilities, end) ?? sub(iv(b.liabilitiesAndEquity, end) ?? totalAssets, equity);
      const currentLiabilities = iv(b.currentLiabilities, end);
      const outstanding = iv(b.sharesOutstanding, end) ?? iv(b.cover, end);
      return {
        date: end,
        values: {
          totalAssets,
          currentAssets,
          inventory: iv(b.inventory, end),
          totalNonCurrentAssets: iv(b.nonCurrentAssets, end) ?? sub(totalAssets, currentAssets),
          totalLiabilitiesNetMinorityInterest: liabilities,
          currentLiabilities,
          totalNonCurrentLiabilitiesNetMinorityInterest:
            iv(b.nonCurrentLiabilities, end) ?? sub(liabilities, currentLiabilities),
          totalEquityGrossMinorityInterest: equity,
          shareIssued: iv(b.sharesIssued, end) ?? outstanding,
          ordinarySharesNumber: outstanding,
        },
      };
    });

    return { income, cashflow, balance };
  };

  const quarterly = build("quarterly");
  const annual = build("annual");
  const provisional = await addProvisionalQuarter(cik!, quarterly.income, quarterly.cashflow, quarterly.balance).catch(
    () => undefined,
  );
  return {
    provisional,
    income: { quarterly: quarterly.income, annual: annual.income },
    cashflow: { quarterly: quarterly.cashflow, annual: annual.cashflow },
    balance: { quarterly: quarterly.balance, annual: annual.balance },
  };
}
