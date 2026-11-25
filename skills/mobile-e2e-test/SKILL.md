---
name: mobile-e2e-test
description: Executes supplied cases or an Argus baseline on authorized local Android and iOS physical devices with Appium. Use when cases need to run on a real Android or iOS device, directly or as a stage of an Argus workflow.
---

# Mobile E2E

Goal: every approved case in scope leaves a real business-state assertion and traceable evidence on an authorized local physical device, with no change to any app repository. Simulators and cloud devices are outside this release. Shared rules live in the [Argus contract](../argus/references/contracts.md), file locations in [private storage rules](../setup-argus/references/storage.md), and platform choice in [platform routing](../decision-router/references/platform-routing.md); read the section you need.

Inputs: approved cases, authorized device matrix, App artifact, service target, budget, and `workspacePath`. Human approval releases execution.

## 1. Identify the app and test scope

For direct calls, follow [workflow composition](../argus/references/workflows.md): reuse a verified run, or normalize supplied cases through [case import](../prd-to-cases/references/existing-cases.md) and scoped setup. Design and human review come before exploration or script generation, and published discovery before execution; the full PRD workflow stays as it is. Probe calls keep the narrower boundary in [页面探针](#页面探针).

- Identify the authorized app and read the PRD and available business rules. Source code and a project path are optional; device and app evidence suffice when no repository is available.
- Scripts, dependencies, and outputs go in the private run directory; any app repository stays read-only.

## 2. Populate and validate private configuration

Populate `projectDir/mobile-private.json` per [mobile private config](references/private-config.md), which owns reuse, device and app detection, accounts, and how to ask for missing fields. Then validate:

```text
python3 <this-skill>/scripts/validate_config.py <projectDir>/mobile-private.json
```

The execution process reads role/tenant accounts from `accounts` into memory. When a case requires login, the matching account must exist before execution; report only the file path and missing field names, and never print credentials.

Done when the validator prints `mobile config valid`.

## 3. Check platform prerequisites

Install or verify missing Appium components per [Appium setup](references/appium.md).

- Android uses Appium UiAutomator2. Check ADB authorization, the named device serial, OS version, application ID, APK, and installed app version.
- iOS uses Appium XCUITest and WebDriverAgent. Check Xcode, driver, UDID, OS version, developer mode, trust, signing, provisioning, bundle ID, and installed app version.
- Use the device named in the config; a missing prerequisite blocks that platform.

## 4. Isolate device sessions

Freeze the new run and claim bindings per the [resource planning contract](../argus/references/execution-planning.md#新-run-执行规划必需), binding the authorized device, actual host ports, and the full account combination in the host-wide lease registry. Verify actual capabilities match the lease. Devices, accounts, and business resources are mutually exclusive across runs; one device hosts at most one mutable UI session, and different isolated devices may run concurrently. On timeout or disconnect, keep the lease until the worker and Session are confirmed stopped; age alone never reassigns it.

For direct invocation, obtain published scripts, discovery and scripts gate results from [script generation](../argus/skills/script-generation/SKILL.md); delegate UI map preparation and missing locators to [page exploration](../argus/skills/page-exploration/SKILL.md). When dispatched by Argus, reuse completed handoffs with matching hashes. Generation keeps the existing Appium language/framework and leases no device.

Two-phase generation executes the published entries in `cases/execution-cases.json`; human review and the original plan stay bound to the immutable `cases/cases.json`. Complete bind and the scripts gate per [artifact lifecycle](../argus/references/lifecycle.md); approval files stay untouched and bind aligns the runner.

- Use stable accessibility or resource IDs.
- Switch explicitly between native and WebView contexts. A WebView that cannot be inspected blocks its cases; an external browser is not a substitute.

### 页面探针

Called by page exploration after this skill's configuration, authorization and device/session checks. Return probe receipts only; script handoff, business execution, and overall completion are out of scope. The exploration coordinator owns plans, budgets, shared maps and readiness checks. Android and iOS keep separate locators and native/WebView contexts.

- Probe necessary controls first: accessibility ID, Android resource-id or stable native strategy; on iOS prefer accessibility ID, predicate or class chain. XPath is a fallback. Validate uniqueness and the action's actual usability. Cache locator descriptions only; reacquire elements after transitions or stale references because Appium element IDs expire.
- Fetch page source only when targeted probes and existing scoped evidence cannot resolve required controls. Share that source among needs on the same stable screen and parse locally. When a driver returns the full hierarchy, record the real getPageSource cost, keep only redacted relevant evidence, and report it as a full-tree fetch.
- Optional exploration screenshots need a planned visual check or ambiguity; mandatory attempt/failure evidence below is separate. Measure getPageSource, findElement/findElements, screenshot, navigation and session commands separately, labelled UiAutomator2 or XCUITest/WDA, and separate command transport time from host reasoning.
- Before each command obtain the coordinator's exploration.py allow result, and bound client/transport and explicit waits (including implicit-wait cost) by its timeoutMs. A hung in-flight command blocks that session until safely stopped; recovery commands start only after that, never just because a host timer expired. The coordinator alone updates budgets; independent devices proceed separately.

## 5. Run cases and verify business state

- Run normal, error/permission, and cross-page cases.
- Create isolated data through the business API and record resource IDs.
- Assert real UI behavior, then verify final business state through the API, waiting for asynchronous final states.
- Before each case, decide whether its acceptance criteria require MySQL. If so, the main agent dispatches a separate SQL agent and merges its receipt under the [database verification rules](../argus/references/mysql.md); the business runner runs business assertions only. Otherwise no database connection is opened.

## 6. Save attempt evidence

- Save each attempt, first failure, redacted assertions, screenshots, device and Appium logs, page source, and video when available. Playwright traces do not apply.
- Keep the raw runner output at `evidence/appium-results.json`; the execution gate checks it.
- Missing evidence is `evidence_missing`; a screenshot alone does not pass a case. A retry after an earlier failure stays flaky.
- For specific screenshot checks, prepare clear original or cropped screenshots for the frozen `vision` subagent using the [visual-check prompt](../argus/references/agents.md#视觉检查); business-state assertions remain required.

## 7. Reproduce failures and clean resources

- Reproduce failures and classify product, environment, data, test, flaky, or unknown. Apply [page exploration and failure diagnostics](../argus/references/page-diagnostics.md) to evidence selection, repair limits, and run metrics.
- Change product code only with separate authorization.
- Clean only registered resources, read back cleanup, close Appium/WDA sessions, and release the device. On resume, inspect leftover resources before acting.

## 8. Check results and delivery

- Record defects through bug-reporter and read back the selected Bug table and run summary. Coverage comes from the execution gate, not a separate script.
- Report each platform and device. A blocked side of `both` blocks the combined result.

## Completion criteria

- Pass requires all mandatory cases and applicable normal/error/permission obligations in the frozen scope, physical-device business-state checks, failure evidence, exact cleanup, and the execution gate. Supplied-case runs report only that baseline and keep related gaps and partial status.
- App launch, generated scripts, mocks, or simulator runs are not device acceptance.
- Credentials and evidence stay in protected local storage.

## Android session troubleshooting

When session creation fails, keep the first Appium error and distinguish ADB authorization, hidden API policy, Appium Settings startup, and UiAutomator2 startup. Check the selected device serial, connection, Appium and driver versions, driver doctor, relevant Appium logs, and redacted device logcat around the failure. For Appium Settings startup, inspect its installed/enabled state and the specific launch or crash error. Treat later errors as separate failures, and name a cause only with evidence.

If the installed UiAutomator2 driver supports `appium:ignoreHiddenApiPolicyError` and the failure is specifically a rejected hidden API policy change, retry once with that capability and record the limitation. It only ignores that policy-change failure; Settings startup and other features still need their own evidence. See the [UiAutomator2 driver documentation](https://github.com/appium/appium-uiautomator2-driver) for the installed version.

Request a device setting or permission change only when the observed error or verified driver documentation links it to the failing step and the selected test needs it. Explain the evidence and exact setting; ordinary ADB connectivity alone does not justify extra USB debugging security settings. With insufficient evidence, continue non-destructive diagnosis and report the cause as unknown. Device reset, data clearing, app uninstall, and unrelated permission grants are not troubleshooting steps. If a necessary action cannot be performed or verified, mark affected cases BLOCKED and keep evidence.
