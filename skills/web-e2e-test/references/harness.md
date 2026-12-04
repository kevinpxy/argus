# Web harness helper

## 前置记录 ID

前置标为 `data` 的用例用这个 helper 取记录 ID，返回 `{前置序号: [ID, ...]}`。回执哈希写进 test annotation，供 execution 门禁核对通过的执行读的是当前回执，结论以门禁输出为准。

```ts
import { test } from '@playwright/test';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

export function preconditionIds(runDir: string, caseId: string): Record<number, string[]> {
  const file = join(runDir, 'evidence', caseId, 'precondition.json');
  test.skip(!existsSync(file), `missing precondition evidence: evidence/${caseId}/precondition.json`);
  const content = readFileSync(file);
  test.info().annotations.push({
    type: 'argus-precondition',
    description: `${caseId}:${createHash('sha256').update(content).digest('hex')}`,
  });
  return Object.fromEntries(JSON.parse(content.toString()).items.map((i: any) => [i.index, i.ids]));
}
```

## 角色登录证据

多角色或同角色多实例用例在各实例登录后调用 `recordActor`，把脱敏账号指纹写进 test annotation，供 execution 门禁核对。

```ts
export function recordActor(
  caseId: string,
  actor: { alias: string; role: string; tenant?: string },
  account: { username: string; principalId?: string },
): void {
  const digest = (s: string) =>
    createHash('sha256').update(JSON.stringify(s.trim().toLowerCase())).digest('hex');
  const identities = [`account:user:${digest(account.username)}`];
  if (account.principalId) identities.push(`account:principal:${digest(account.principalId)}`);
  test.info().annotations.push({
    type: 'argus-actor',
    description: JSON.stringify({
      caseId, alias: actor.alias, role: actor.role, tenant: actor.tenant ?? '', identities,
    }),
  });
}
```

## 证据与原始输出

产物视图只从 `evidence/<caseId>/` 取失败证据，所以 Playwright 的截图、trace 和录屏要按用例归档到这里。每个 test 加 `{ annotation: { type: 'argus-case', description: '<caseId>' } }`，harness 放下面的 reporter；未按预期结束的执行把附件复制到 `evidence/<caseId>/<轮次>/`。它同时把每次调用的 json 报告追加进 `raw/playwright-results.json` 的 `runs`，定向重跑记为新一轮。缺口以 execution 门禁输出为准；确实无法安全留存的证据在诊断中标 `evidence_missing`。

```ts
// harness/argus-evidence.ts
import type { Reporter, TestCase, TestResult } from '@playwright/test/reporter';
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { basename, join } from 'node:path';

export default class ArgusEvidence implements Reporter {
  constructor(private options: { runDir: string }) {}
  onTestEnd(test: TestCase, result: TestResult) {
    const caseId = test.annotations.find((a) => a.type === 'argus-case')?.description;
    if (!caseId || result.status === test.expectedStatus) return;
    const caseDir = join(this.options.runDir, 'evidence', caseId);
    const round = existsSync(caseDir) ? readdirSync(caseDir).filter((n) => /^\d+$/.test(n)).length + 1 : 1;
    const target = join(caseDir, String(round));
    mkdirSync(target, { recursive: true });
    for (const a of result.attachments) if (a.path && existsSync(a.path)) copyFileSync(a.path, join(target, basename(a.path)));
  }
  onEnd() {
    const last = join(this.options.runDir, 'raw/playwright-output/last-results.json');
    if (!existsSync(last)) return;
    const file = join(this.options.runDir, 'raw/playwright-results.json');
    const all = existsSync(file) ? JSON.parse(readFileSync(file, 'utf8')) : { schemaVersion: 1, runner: 'playwright', runs: [] };
    all.runs.push(JSON.parse(readFileSync(last, 'utf8')));
    writeFileSync(file, JSON.stringify(all));
  }
}
```

配置里 Playwright 自身的输出放 `raw/playwright-output`（每次调用开头会被清空），json reporter 排在前面先写出本次报告，失败时保留 trace、截图和录屏：

```ts
outputDir: join(runDir, 'raw/playwright-output'),
reporter: [['json', { outputFile: join(runDir, 'raw/playwright-output/last-results.json') }], ['./argus-evidence.ts', { runDir }]],
use: { trace: 'retain-on-failure', screenshot: 'only-on-failure', video: 'retain-on-failure' },
```
