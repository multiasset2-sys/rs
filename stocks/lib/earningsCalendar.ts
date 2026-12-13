import "server-only";
import { getStocks } from "./data";
import { getDoc, setDoc } from "./store";
import { fetchEarningsDates } from "./yahoo";

// 등록 종목의 실적발표 일정. 매주 일요일 크론이 새로 받아 저장한다.

export type EarningsEvent = { symbol: string; name: string; date: string; estimate: boolean };
export type EarningsCalendar = {
  updatedAt: string;
  // 한국 시간 기준 날짜. from은 업데이트한 날, to는 그로부터 7일 뒤.
  from: string;
  to: string;
  // 날짜가 알려진 모든 예정 일정(가까운 순). 이번 주 것은 from~to로 걸러 쓴다.
  events: EarningsEvent[];
};

const KEY = "earnings:calendar";

export const kstDate = (iso: string | number) =>
  new Date(new Date(iso).getTime() + 9 * 3600_000).toISOString().slice(0, 10);

export async function updateEarningsCalendar(): Promise<EarningsCalendar> {
  const stocks = await getStocks();
  const dates = await fetchEarningsDates(stocks.map((s) => s.symbol));
  const now = Date.now();
  const from = kstDate(now);
  const calendar: EarningsCalendar = {
    updatedAt: new Date(now).toISOString(),
    from,
    to: kstDate(now + 7 * 86400_000),
    events: stocks
      .flatMap((s) => (dates[s.symbol] ? [{ symbol: s.symbol, name: s.name, ...dates[s.symbol] }] : []))
      .filter((e) => kstDate(e.date) >= from)
      .sort((a, b) => a.date.localeCompare(b.date)),
  };
  await setDoc(KEY, calendar);
  return calendar;
}

// 종목을 넣거나 빼거나 이름을 바꾼 직후에 부른다. 일정을 못 받아도 종목 작업은 그대로 끝낸다(일요일 크론이 다시 받는다).
export async function syncEarningsCalendar(): Promise<void> {
  await updateEarningsCalendar().catch(() => null);
}

// 아직 한 번도 받은 적이 없으면 그 자리에서 받는다.
export async function getEarningsCalendar(): Promise<EarningsCalendar | null> {
  const saved = await getDoc<EarningsCalendar>(KEY);
  if (saved) return saved;
  try {
    return await updateEarningsCalendar();
  } catch {
    return null;
  }
}
