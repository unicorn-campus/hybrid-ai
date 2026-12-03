// 검색기 애니메이션(walkthrough.html)의 영상 모드를 장면별 PNG로 찍고 ffmpeg로 MP4를 만듦.
// 실행: node record.js stills e04      -> 장면마다 정지 화면 한 장(배치 점검용)
//       node record.js video e01 e04 e14 -> video/{id}.mp4
const path = require('path'), fs = require('fs'), { execFileSync } = require('child_process');
const G = execFileSync('npm', ['root', '-g'], { shell: true }).toString().trim();
const { chromium } = require(path.join(G, '@playwright/mcp/node_modules/playwright'));

const PAGE = path.resolve(__dirname, '../walkthrough.html');
const FPS = 30, MOVE = 1.3;                       // 열차가 움직이는 첫 1.3초만 30fps로 찍고 나머지는 정지 화면을 늘림
const [mode, ...ids] = process.argv.slice(2);

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1.5 });
  for (const id of ids) {
    const dir = path.join(require('os').tmpdir(), 'walkthrough-frames', id);
    fs.rmSync(dir, { recursive: true, force: true }); fs.mkdirSync(dir, { recursive: true });
    await page.goto('about:blank');               // 해시만 바뀌면 페이지를 다시 읽지 않으므로 비우고 엶
    await page.goto('file:///' + PAGE.replace(/\\/g, '/') + '#video-' + id);
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(500);
    const vt = await page.evaluate(() => window.__vt);
    const list = []; let n = 0;
    const shot = async (t, d) => {
      await page.evaluate(x => window.__seek(x), t);
      const f = path.join(dir, String(n++).padStart(5, '0') + '.png');
      await page.screenshot({ path: f });
      list.push([f, d]);
    };
    for (const e of vt) {
      if (mode === 'stills') { await shot(e.start + Math.min(e.dur - 0.1, 2), e.dur); continue; }
      if (e.anim) {
        const k = Math.round(MOVE * FPS);
        for (let i = 0; i < k; i++) await shot(e.start + i / FPS, 1 / FPS);
        await shot(e.start + MOVE + 0.05, e.dur - MOVE);
      } else await shot(e.start + 0.01, e.dur);
    }
    if (mode === 'video') {
      const txt = list.map(([f, d]) => `file '${f.replace(/\\/g, '/')}'\nduration ${d.toFixed(4)}`).join('\n') + `\nfile '${list[list.length - 1][0].replace(/\\/g, '/')}'\n`;
      const lf = path.join(dir, 'list.txt'); fs.writeFileSync(lf, txt);
      
      const out = path.join(__dirname, id + '.mp4');
      execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', lf, '-vf', `fps=${FPS},format=yuv420p`,
        '-c:v', 'libx264', '-preset', 'slow', '-crf', '18', '-movflags', '+faststart', out]);
      const total = vt.reduce((a, e) => a + e.dur, 0);
      console.log(`${id}: ${n} frames, ${total.toFixed(1)}s -> ${out}`);
    } else console.log(`${id}: ${n} stills -> ${dir}`);
  }
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
