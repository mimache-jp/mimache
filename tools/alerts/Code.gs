/**
 * みまチェ：Google アラートのメールから、見出しと URL だけを取り出して、みまチェの巡回に渡す。
 * 運営用の Gmail（mimache.support@gmail.com）の Google Apps Script で動かす。鍵は使わない
 * （Google の ID トークンで名乗り、みまチェの側で運営用の Gmail かどうかを確かめる）。
 * 使い方は tools/alerts/README.md。最初に setup を1回だけ実行する。
 */
var WORKER = "https://mimache-worker.mimache-support.workers.dev/inbox/alerts";
var LABEL = "mimache-送信済み";
var QUERY = 'from:googlealerts-noreply@google.com newer_than:3d -label:"' + LABEL + '"';

/** 最初に1回だけ実行：10分ごとに run が動くようにする（同じものが2つできないよう、前のものを消してから作る） */
function setup() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === "run") ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger("run").timeBased().everyMinutes(10).create();
  GmailApp.getUserLabelByName(LABEL) || GmailApp.createLabel(LABEL);
  run();
}

/** 10分ごと：まだ送っていないアラートのメールから、見出しと URL を取り出して送る */
function run() {
  var label = GmailApp.getUserLabelByName(LABEL) || GmailApp.createLabel(LABEL);
  var threads = GmailApp.search(QUERY, 0, 30);
  if (!threads.length) return;
  var items = [];
  threads.forEach(function (th) {
    th.getMessages().forEach(function (m) {
      items = items.concat(extract(m.getBody(), m.getDate()));
    });
  });
  if (items.length) {
    var res = UrlFetchApp.fetch(WORKER, {
      method: "post",
      contentType: "application/json",
      headers: { Authorization: "Bearer " + ScriptApp.getIdentityToken() },
      payload: JSON.stringify({ items: items.slice(0, 100) }),
      muteHttpExceptions: true,
    });
    if (res.getResponseCode() !== 200) {
      console.log("みまチェに送れませんでした：" + res.getResponseCode());
      return;                                   // 送れなかったものは、次の回にもう一度送る
    }
  }
  threads.forEach(function (th) { th.addLabel(label); });
}

/** アラートのメールの本文から、記事の見出しと URL（Google の転送 URL の中の url=）を取り出す */
function extract(html, date) {
  var out = [];
  var re = /<a[^>]+href="(https:\/\/www\.google\.com\/url\?[^"]+)"[^>]*>([\s\S]*?)<\/a>/g;
  var m;
  while ((m = re.exec(html)) !== null) {
    var href = m[1].replace(/&amp;/g, "&");
    var u = /[?&]url=([^&]+)/.exec(href);
    if (!u) continue;
    var url = decodeURIComponent(u[1]);
    var title = m[2].replace(/<[^>]*>/g, "").replace(/&amp;/g, "&").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/\s+/g, " ").trim();
    if (url.indexOf("https://") !== 0 || /(^|\.)google\.com\//.test(url.replace("https://", "")) || title.length < 8) continue;
    out.push({ title: title, url: url, at: date.toISOString() });
  }
  return out;
}
