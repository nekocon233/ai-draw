/** 只存储不压缩的 ZIP。包里大多是 PNG，再压也小不了多少，这样就不用引入压缩库。 */

export interface ZipEntry {
  name: string;
  data: Uint8Array;
}

const TABLE = Uint32Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

export function crc32(data: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < data.length; i++) c = TABLE[(c ^ data[i]) & 255] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

export const textBytes = (text: string) => new TextEncoder().encode(text);

export function zipStore(entries: ZipEntry[], now = new Date()): Uint8Array<ArrayBuffer> {
  const time = now.getHours() << 11 | now.getMinutes() << 5 | now.getSeconds() >> 1;
  const date = Math.max(0, now.getFullYear() - 1980) << 9 | now.getMonth() + 1 << 5 | now.getDate();
  const files = entries.map(entry => ({ ...entry, path: textBytes(entry.name), crc: crc32(entry.data) }));
  const size = files.reduce((sum, file) => sum + 30 + 46 + file.path.length * 2 + file.data.length, 22);
  const out = new Uint8Array(size), view = new DataView(out.buffer);
  let at = 0;
  const u16 = (value: number) => { view.setUint16(at, value, true); at += 2; };
  const u32 = (value: number) => { view.setUint32(at, value, true); at += 4; };
  const bytes = (data: Uint8Array) => { out.set(data, at); at += data.length; };
  // 2048：文件名是 UTF-8
  const common = (file: (typeof files)[number]) => { u16(20); u16(2048); u16(0); u16(time); u16(date); u32(file.crc); u32(file.data.length); u32(file.data.length); u16(file.path.length); u16(0); };
  const offsets = files.map(file => {
    const offset = at;
    u32(0x04034b50); common(file); bytes(file.path); bytes(file.data);
    return offset;
  });
  const directory = at;
  files.forEach((file, index) => { u32(0x02014b50); u16(20); common(file); u16(0); u16(0); u16(0); u32(0); u32(offsets[index]); bytes(file.path); });
  const length = at - directory;
  u32(0x06054b50); u16(0); u16(0); u16(files.length); u16(files.length); u32(length); u32(directory); u16(0);
  return out;
}
