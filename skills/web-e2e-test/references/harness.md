# Web harness helper

## 前置记录 ID

前置标为 `data` 的用例用这个 helper 取记录 ID，返回 `{前置序号: [ID, ...]}`。回执哈希写进 test annotation，供 execution 门禁核对通过的执行读的是当前回执，结论以门禁输出为准。

```ts
import { test } from '@playwright/test';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

export function preconditionIds(runDir: string, caseId: string): Record<number, string[]> {
  const file = join(runDir, 'evidence/preconditions', `${caseId}.json`);
  test.skip(!existsSync(file), `missing precondition evidence: evidence/preconditions/${caseId}.json`);
  const content = readFileSync(file);
  test.info().annotations.push({
    type: 'argus-precondition',
    description: `${caseId}:${createHash('sha256').update(content).digest('hex')}`,
  });
  return Object.fromEntries(JSON.parse(content.toString()).items.map((i: any) => [i.index, i.ids]));
}
```
