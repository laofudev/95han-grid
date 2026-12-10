import { test } from 'node:test'
import assert from 'node:assert/strict'
import { axisDateLabel, dateOnly } from '../src/lib/dateLabel.ts'
import { detailHref, homeHref, parseWindow } from '../src/lib/modeUrl.ts'

test('横轴日期去掉 T00:00:00，分时保留时分', () => {
  assert.equal(axisDateLabel('2026-07-30T00:00:00'), '07-30')
  assert.equal(axisDateLabel('2026-07-30'), '07-30')
  assert.equal(axisDateLabel('2026-12-10T14:55:00'), '12-10 14:55')
})
test('标题日期只保留日期', () => {
  assert.equal(dateOnly('2026-12-10T00:00:00'), '2026-12-10')
})
test('链接带 mode 与 w', () => {
  assert.equal(homeHref('intraday', 15), '/?mode=intraday&w=15')
  assert.equal(detailHref('588000.SH', 'daily', 90), '/detail/588000.SH?mode=daily&w=90')
  assert.equal(parseWindow(null, 'intraday'), 15)
  assert.equal(parseWindow('30', 'intraday'), 15)
  assert.equal(parseWindow('365', 'daily'), 365)
})
