import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { createWorker, PSM } from 'tesseract.js';

const require = createRequire(import.meta.url);
const langPath = join(dirname(require.resolve('@tesseract.js-data/rus')), '4.0.0_best_int');
const worker = await createWorker('rus', 1, { langPath, cacheMethod: 'none' });
const batch = process.argv[2] === '--batch';
try {
  await worker.setParameters({ tessedit_pageseg_mode: PSM.SPARSE_TEXT });
  if (!batch) {
    const { data } = await worker.recognize(process.argv[2]);
    process.stdout.write(data.text);
  } else {
    const pages = JSON.parse(await readFile(process.argv[3], 'utf8'));
    for (const { page, image } of pages) {
      const deadline = setTimeout(() => process.exit(2), 90_000);
      try {
        const { data } = await worker.recognize(image, {}, { text: true, tsv: true });
        console.log(JSON.stringify({ page, text: data.text, tsv: data.tsv }));
      } catch {
        console.log(JSON.stringify({ page, error: true }));
      } finally {
        clearTimeout(deadline);
      }
    }
  }
} finally {
  await worker.terminate();
}
