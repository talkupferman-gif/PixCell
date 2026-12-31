export type NpyMask = {
  width: number;
  height: number;
  values: Uint8Array;
};

function readHeaderLength(view: DataView, major: number): { headerLen: number; headerStart: number } {
  if (major === 1) {
    return { headerLen: view.getUint16(8, true), headerStart: 10 };
  }
  if (major === 2 || major === 3) {
    return { headerLen: view.getUint32(8, true), headerStart: 12 };
  }
  throw new Error("Unsupported NumPy mask version");
}

export function parseNpyMask(buffer: ArrayBuffer): NpyMask {
  const bytes = new Uint8Array(buffer);
  if (bytes.length < 10 || bytes[0] !== 0x93) {
    throw new Error("Mask is not a NumPy array");
  }
  const magic = String.fromCharCode(bytes[1], bytes[2], bytes[3], bytes[4], bytes[5]);
  if (magic !== "NUMPY") {
    throw new Error("Mask is not a NumPy array");
  }
  const view = new DataView(buffer);
  const { headerLen, headerStart } = readHeaderLength(view, bytes[6]);
  const header = new TextDecoder("ascii").decode(bytes.subarray(headerStart, headerStart + headerLen));
  const descr = /'descr':\s*'([^']+)'/.exec(header)?.[1];
  const fortran = /'fortran_order':\s*(True|False)/.exec(header)?.[1] === "True";
  const shapeMatch = /'shape':\s*\((\d+),\s*(\d+)\)/.exec(header);
  if (!descr || !shapeMatch) {
    throw new Error("NumPy mask header is incomplete");
  }
  if (fortran) {
    throw new Error("Fortran-order NumPy masks are not supported");
  }
  const height = Number(shapeMatch[1]);
  const width = Number(shapeMatch[2]);
  const dataStart = headerStart + headerLen;
  const count = height * width;
  const values = new Uint8Array(count);
  if (descr === "|u1" || descr === "|b1" || descr === "u1") {
    if (dataStart + count > bytes.length) throw new Error("NumPy mask data is truncated");
    values.set(bytes.subarray(dataStart, dataStart + count));
  } else if (descr === "<u2" || descr === "|u2") {
    if (dataStart + count * 2 > bytes.length) throw new Error("NumPy mask data is truncated");
    for (let i = 0; i < count; i++) values[i] = view.getUint16(dataStart + i * 2, true) ? 1 : 0;
  } else if (descr === "<i8" || descr === "<i4") {
    const step = descr === "<i8" ? 8 : 4;
    if (dataStart + count * step > bytes.length) throw new Error("NumPy mask data is truncated");
    for (let i = 0; i < count; i++) {
      const value = step === 8 ? Number(view.getBigInt64(dataStart + i * 8, true)) : view.getInt32(dataStart + i * 4, true);
      values[i] = value ? 1 : 0;
    }
  } else {
    throw new Error(`Unsupported NumPy mask dtype ${descr}`);
  }
  for (let i = 0; i < count; i++) values[i] = values[i] ? 1 : 0;
  return { width, height, values };
}

export function npyMaskToRgba(mask: NpyMask): Uint8ClampedArray {
  const pixels = new Uint8ClampedArray(mask.width * mask.height * 4);
  for (let i = 0; i < mask.values.length; i++) {
    if (!mask.values[i]) continue;
    const offset = i * 4;
    pixels[offset] = 255;
    pixels[offset + 1] = 255;
    pixels[offset + 2] = 255;
    pixels[offset + 3] = 255;
  }
  return pixels;
}

export async function npyMaskObjectUrl(buffer: ArrayBuffer, color = "#7dcea0"): Promise<string> {
  const mask = parseNpyMask(buffer);
  const canvas = document.createElement("canvas");
  canvas.width = mask.width;
  canvas.height = mask.height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Could not draw NumPy mask");
  const rgb = [1, 3, 5].map((offset) => parseInt(color.slice(offset, offset + 2), 16));
  const image = context.createImageData(mask.width, mask.height);
  for (let i = 0; i < mask.values.length; i++) {
    if (!mask.values[i]) continue;
    const offset = i * 4;
    image.data[offset] = rgb[0];
    image.data[offset + 1] = rgb[1];
    image.data[offset + 2] = rgb[2];
    image.data[offset + 3] = 220;
  }
  context.putImageData(image, 0, 0);
  const blob = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob((value) => (value ? resolve(value) : reject(new Error("Could not encode mask preview"))), "image/png");
  });
  return URL.createObjectURL(blob);
}
