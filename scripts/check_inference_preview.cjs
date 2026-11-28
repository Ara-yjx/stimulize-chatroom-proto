// Run against the loopback acceptance launcher only. Never use production accounts.
const { chromium } = require('playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

async function main() {
  const state = process.argv[2];
  const room = process.argv[3] || 'luna';
  assert(['luna', 'sonnet'].includes(room));
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    await page.route('**/*', route => {
      const href = new URL(route.request().url());
      if (href.hostname === 'cdn.jsdelivr.net' && href.pathname === '/npm/jquery@3.7.1/dist/jquery.min.js') {
        return route.fulfill({ path: path.resolve(__dirname, '../frontend/node_modules/jquery/dist/jquery.min.js'),
          contentType: 'application/javascript' });
      }
      if (['127.0.0.1', 'localhost'].includes(href.hostname)) return route.continue();
      return route.abort();
    });
    const base = 'http://127.0.0.1:15850/#/chatroom/scid_accept_' + room;
    await page.goto(base);
    const password = fs.readFileSync(path.join(state, 'login.txt'), 'utf8').match(/^Password: (.+)$/m)[1];
    await page.getByPlaceholder('Enter username').first().fill('inference-tester');
    await page.getByPlaceholder('Enter password', {exact:true}).first().fill(password);
    await page.getByRole('button', {name:'Login',exact:true}).first().click();
    const launch = page.getByRole('button', {name:/Save, Activate, and Launch Preview/i});
    await launch.waitFor();
    if (!process.argv.includes('--usage-only')) await exerciseWidget(page, launch);
    const response = page.waitForResponse(r => r.url().includes('/api/getChatroomUsage') && r.request().method() === 'POST');
    await page.goto(base + '/usage');
    const totals = (await (await response).json()).data.usage.totals;
    assert(totals.output_tokens > 0 && totals.estimated_cost_usd > 0);
    assert.equal(totals.total_tokens, totals.input_tokens + totals.cache_read_input_tokens + totals.cache_write_input_tokens + totals.output_tokens);
    const statistic = page.locator('.arco-statistic').filter({hasText:'Total Token'});
    await statistic.waitFor();
    assert.equal(Number((await statistic.locator('.arco-statistic-content').innerText()).replace(/[^0-9]/g,'')), totals.total_tokens);
    await page.getByText('Approx. Total USD', {exact:true}).waitFor();
    console.log(room, 'verified UI total:', totals);
  } finally { await browser.close(); }
}

async function exerciseWidget(page, launch) {
    await launch.click();
    const widget = page.frameLocator('iframe[title="Chatroom preview 1"]');
    const start = widget.getByRole('button', {name:/start/i});
    const input = widget.getByPlaceholder('Type a message...');
    await start.or(input).first().waitFor({timeout:15000});
    if (await start.isVisible()) await start.click();
    await input.fill('What is one advantage of commuting by train? Please answer briefly.');
    await input.press('Enter');
    const frame = await page.locator('iframe[title="Chatroom preview 1"]').elementHandle().then(f => f.contentFrame());
    await frame.waitForFunction(() => window.StimulizeChatroom?.getHistory()?.some(m => m.role === 'ai' && m.content),
      undefined, {timeout:44000});
}
main().catch(e => { console.error(e.message); process.exitCode = 1; });
