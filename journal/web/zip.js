'use strict';
/* Backup files: a ZIP with entries.json and the screenshots. Written uncompressed, read uncompressed or deflated. */
const {zip, unzip} = (() => {
  const crcTable = Uint32Array.from({length: 256}, (_, n) => { for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ n >>> 1 : n >>> 1; return n });
  const crc32 = bytes => { let c = -1; for (const b of bytes) c = crcTable[(c ^ b) & 255] ^ c >>> 8; return (c ^ -1) >>> 0 };
  const zip = files => {
    const parts = [], directory = [];
    let offset = 0;
    for (const [name, bytes] of files) {
      const label = new TextEncoder().encode(name), shared = new DataView(new ArrayBuffer(26));
      [[0, 20], [2, 0x800], [8, 0x21]].forEach(([at, v]) => shared.setUint16(at, v, true)); // version, UTF-8 names, 1 Jan 1980
      [[10, crc32(bytes)], [14, bytes.length], [18, bytes.length]].forEach(([at, v]) => shared.setUint32(at, v, true));
      shared.setUint16(22, label.length, true);
      const tail = new DataView(new ArrayBuffer(14));
      tail.setUint32(10, offset, true);
      parts.push(Uint8Array.of(0x50, 0x4b, 3, 4), shared, label, bytes);
      directory.push(Uint8Array.of(0x50, 0x4b, 1, 2, 20, 0), shared, tail, label);
      offset += 30 + label.length + bytes.length;
    }
    const end = new DataView(new ArrayBuffer(22)), size = directory.reduce((n, p) => n + p.byteLength, 0);
    end.setUint32(0, 0x06054b50, true); end.setUint16(8, files.length, true); end.setUint16(10, files.length, true);
    end.setUint32(12, size, true); end.setUint32(16, offset, true);
    return new Blob([...parts, ...directory, end], {type: 'application/zip'});
  };
  const unzip = bytes => {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength), files = new Map();
    let end = bytes.length - 22;
    while (end >= 0 && view.getUint32(end, true) !== 0x06054b50) end--;
    if (end < 0) throw new Error('not a zip');
    let at = view.getUint32(end + 16, true);
    for (let i = view.getUint16(end + 10, true); i > 0; i--) {
      if (view.getUint32(at, true) !== 0x02014b50) throw new Error('broken zip');
      const method = view.getUint16(at + 10, true), packed = view.getUint32(at + 20, true), size = view.getUint32(at + 24, true), nameLength = view.getUint16(at + 28, true), local = view.getUint32(at + 42, true);
      const name = new TextDecoder().decode(bytes.subarray(at + 46, at + 46 + nameLength));
      const from = local + 30 + view.getUint16(local + 26, true) + view.getUint16(local + 28, true), body = bytes.subarray(from, from + packed);
      files.set(name, {size, read: async () => {
        if (method === 0) return body;
        if (method !== 8) throw new Error('unknown compression');
        return new Uint8Array(await new Response(new Blob([body]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).arrayBuffer());
      }});
      at += 46 + nameLength + view.getUint16(at + 30, true) + view.getUint16(at + 32, true);
    }
    return files;
  };
  return {zip, unzip};
})();
