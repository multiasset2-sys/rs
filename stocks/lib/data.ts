import "server-only";
import { deleteDoc, getDoc, setDoc } from "./store";
import type { Analysis, CallNotes, ManualData, Snapshot, StatementRow, Stock } from "./types";
import { SNAPSHOT_VERSION, YAHOO_SOURCE, fetchSnapshot } from "./yahoo";

const SNAPSHOT_TTL_MS = 12 * 60 * 60 * 1000;

export async function getStocks(): Promise<Stock[]> {
  return (await getDoc<Stock[]>("stocks")) ?? [];
}

export async function saveStocks(stocks: Stock[]): Promise<void> {
  await setDoc("stocks", stocks);
}

// Yahoo는 최근 5개 분기·4개 연도만 주므로, 이전에 받아 둔 기간은 버리지 않고 합친다
function mergeRows(older: StatementRow[] = [], newer: StatementRow[]): StatementRow[] {
  const byMonth = new Map<string, StatementRow>();
  for (const row of [...older, ...newer]) byMonth.set(row.date.slice(0, 7), row);
  return [...byMonth.values()].sort((a, b) => a.date.localeCompare(b.date));
}

// reportCurrency를 생략하면 등록된 종목 설정을 따른다 (종목 추가 시점에는 아직 등록 전이라 직접 넘긴다)
export async function refreshSnapshot(symbol: string, reportCurrency?: string): Promise<Snapshot> {
  reportCurrency ??= (await getStocks()).find((s) => s.symbol === symbol)?.reportCurrency;
  const previous = await getDoc<Snapshot>(`snapshot:${symbol}`);
  const snapshot = await fetchSnapshot(symbol, reportCurrency, {
    quarterly: (previous?.dividend?.quarterly ?? []).map((r) => r.date),
    annual: (previous?.dividend?.annual ?? []).map((r) => r.date),
  });
  // Non-GAAP EPS는 최근 4개 분기만 오므로 이전에 받은 분기를 계속 쌓아 둔다
  snapshot.nonGaapEps = { ...previous?.nonGaapEps, ...snapshot.nonGaapEps };
  // 표시 통화나 출처가 바뀌었으면 예전 기준으로 저장된 기간과 섞지 않는다
  if (
    previous &&
    previous.financialCurrency === snapshot.financialCurrency &&
    previous.financialsSource === snapshot.financialsSource &&
    // SEC 공시는 매번 전체 기간을 다시 받으므로 합칠 필요가 없다
    snapshot.financialsSource === YAHOO_SOURCE
  ) {
    // 지난번에 잠정치로 넣은 분기는 이어 붙이지 않는다(정식 값이 왔거나 다시 잠정치로 계산됐으면 새 데이터에 들어 있다)
    const staleMonth = previous.provisional?.date.slice(0, 7);
    for (const statement of ["income", "cashflow", "balance", "dividend"] as const) {
      for (const period of ["quarterly", "annual"] as const) {
        const older = (previous[statement]?.[period] ?? []).filter((r) => period !== "quarterly" || r.date.slice(0, 7) !== staleMonth);
        snapshot[statement][period] = mergeRows(older, snapshot[statement][period]);
      }
    }
  }
  await setDoc(`snapshot:${symbol}`, snapshot);
  return snapshot;
}

// 12시간이 지난 데이터는 다시 받아오고, 실패하면 저장된 값을 그대로 쓴다
export async function getSnapshot(symbol: string): Promise<Snapshot | null> {
  const cached = await getDoc<Snapshot>(`snapshot:${symbol}`);
  const fresh = cached && Date.now() - Date.parse(cached.fetchedAt) < SNAPSHOT_TTL_MS;
  if (cached?.version === SNAPSHOT_VERSION && fresh) return cached;
  try {
    return await refreshSnapshot(symbol);
  } catch {
    return cached?.version === SNAPSHOT_VERSION ? cached : null;
  }
}

export async function getManualData(symbol: string): Promise<ManualData> {
  return (await getDoc<ManualData>(`manual:${symbol}`)) ?? { quarterly: {}, annual: {} };
}

export async function saveManualData(symbol: string, data: ManualData): Promise<void> {
  await setDoc(`manual:${symbol}`, data);
}

export async function getAnalysis(symbol: string): Promise<Analysis | null> {
  return getDoc<Analysis>(`analysis:${symbol}`);
}

export async function saveAnalysis(symbol: string, markdown: string): Promise<void> {
  await setDoc(`analysis:${symbol}`, { markdown, updatedAt: new Date().toISOString() });
}

export async function getCallNotes(symbol: string): Promise<CallNotes> {
  return (await getDoc<CallNotes>(`callnotes:${symbol}`)) ?? {};
}

export async function saveCallNotes(symbol: string, notes: CallNotes): Promise<void> {
  await setDoc(`callnotes:${symbol}`, notes);
}

export async function deleteStockData(symbol: string): Promise<void> {
  await Promise.all(
    ["snapshot", "analysis", "callnotes", "manual", "filings"].map((prefix) => deleteDoc(`${prefix}:${symbol}`)),
  );
}
