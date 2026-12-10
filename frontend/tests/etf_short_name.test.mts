import { test } from 'node:test'
import assert from 'node:assert/strict'
import { etfBaseName, etfShortNames, verticalLabel } from '../src/lib/etfShortName.ts'

test('去掉 ETF 及基金公司，不截断', () => {
  assert.equal(etfBaseName('中证2000ETF华泰柏瑞'), '中证2000')
  assert.equal(etfBaseName('银华日利ETF'), '银华日利')
  assert.equal(etfBaseName('港股创新药ETF广发'), '港股创新药')
  assert.equal(etfBaseName('', '588000.SH'), '588000')
})

test('重名时补基金公司', () => {
  const out = etfShortNames([
    { name: '纳指ETF广发' },
    { name: '纳指ETF国泰' },
    { name: '沪深300ETF华泰柏瑞' },
    { name: '沪深300ETF嘉实' },
    { name: '科创50ETF华夏' },
  ])
  assert.deepEqual(out, ['纳指·广发', '纳指·国泰', '沪深300·华泰柏瑞', '沪深300·嘉实', '科创50'])
})

test('竖排每字一行', () => {
  assert.equal(verticalLabel('中证2000'), '中\n证\n2\n0\n0\n0')
})
