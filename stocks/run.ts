// 종목정리 수집기. stocks.py 가 작업 폴더(STOCKS_DATA_DIR)를 채운 뒤 부른다.
//   tsx run.ts collect <출력 폴더>   등록 종목의 자료를 새로 받고, 화면 값(_list.json, <심볼>.json)을 만든다
//   tsx run.ts probe <심볼>          종목 하나를 받아 보기만 한다(등록 전 확인용, 저장하지 않는다)
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { getStocks, refreshSnapshot } from "./lib/data";
import { updateEarningsCalendar } from "./lib/earningsCalendar";
import { exportList, exportStock } from "./lib/exportView";
import { fetchSnapshot } from "./lib/yahoo";

const WORKERS = 3;

async function pool<T>(items: T[], work: (item: T) => Promise<void>) {
  let next = 0;
  await Promise.all(
    Array.from({ length: WORKERS }, async () => {
      while (next < items.length) await work(items[next++]);
    }),
  );
}

async function collect(outDir: string) {
  const stocks = await getStocks();
  if (stocks.length === 0) throw new Error("등록된 종목이 없습니다");
  const failed: string[] = [];
  await pool(stocks, async ({ symbol }) => {
    try {
      await refreshSnapshot(symbol);
    } catch (e) {
      failed.push(symbol); // 지난번에 받아 둔 자료를 그대로 쓴다
      console.error(`받지 못함 ${symbol}: ${e instanceof Error ? e.message.slice(0, 120) : e}`);
    }
  });
  const calendar = await updateEarningsCalendar().then(
    () => true,
    () => false,
  );

  await mkdir(outDir, { recursive: true });
  const write = (name: string, value: unknown) => writeFile(path.join(outDir, `${name}.json`), JSON.stringify(value));
  const list = await exportList();
  const noDetail: string[] = [];
  await pool(list.stocks, async (row) => {
    const detail = await exportStock(row.symbol).catch(() => null);
    if (detail?.hasData) await write(row.symbol, detail);
    else {
      row.hasData = false;
      noDetail.push(row.symbol);
    }
  });
  await write("_list", list);
  console.log(JSON.stringify({ stocks: stocks.length, refreshFailed: failed, calendar, noDetail }));
}

async function probe(symbol: string) {
  const s = await fetchSnapshot(symbol, undefined, { quarterly: [], annual: [] });
  console.log(
    JSON.stringify({
      symbol,
      name: s.name,
      exchange: s.exchange,
      currency: s.currency,
      price: s.quote.price,
      financialsSource: s.financialsSource,
      quarters: s.income.quarterly.length,
      years: s.income.annual.length,
      lastQuarter: s.income.quarterly.at(-1)?.date ?? null,
      calls: s.calls.length,
    }),
  );
}

const [command, arg] = process.argv.slice(2);
const run = command === "collect" && arg ? collect(arg) : command === "probe" && arg ? probe(arg) : null;
if (!run) {
  console.error("사용법: tsx run.ts collect <출력 폴더> | probe <심볼>");
  process.exit(2);
}
run.then(
  () => process.exit(0),
  (e) => {
    console.error(e instanceof Error ? e.message : e);
    process.exit(1);
  },
);
