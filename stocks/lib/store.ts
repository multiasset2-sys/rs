import { mkdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";

// 키-JSON 문서 저장소. 실행하는 동안만 쓰는 작업 폴더(STOCKS_DATA_DIR)에 문서 하나를 파일 하나로 둔다.
// 폴더를 채우고 비우는 일은 stocks.py 가 한다(암호화 묶음 ↔ 작업 폴더).

const DATA_DIR = process.env.STOCKS_DATA_DIR ?? path.join(process.cwd(), ".data");
const fileFor = (key: string) => path.join(DATA_DIR, `${encodeURIComponent(key)}.json`);

export async function getDoc<T>(key: string): Promise<T | null> {
  try {
    return JSON.parse(await readFile(fileFor(key), "utf8")) as T;
  } catch {
    return null;
  }
}

// 글을 자르다 이모지 반쪽(짝 없는 서로게이트)이 남지 않게 온전한 유니코드로 바꿔 저장한다.
const wellFormed = (_key: string, v: unknown) => (typeof v === "string" ? v.toWellFormed() : v);

export async function setDoc(key: string, value: unknown): Promise<void> {
  await mkdir(DATA_DIR, { recursive: true });
  await writeFile(fileFor(key), JSON.stringify(value, wellFormed));
}

export async function deleteDoc(key: string): Promise<void> {
  await rm(fileFor(key), { force: true });
}
