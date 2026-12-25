/**
 * 國中教育會考歷屆試題線上練習 — Google Apps Script 後端
 *
 * 用途：學生帳號（註冊／登入）與作答紀錄（成績＋錯題）存放在
 * 同一份 Google 試算表的兩個工作表：
 *   - 「學生帳號」：account, password, name, created
 *   - 「作答紀錄」：timestamp, account, name, exam_title, score,
 *                   total_questions, wrong_details（JSON 字串）
 *
 * 安裝步驟（老師照 README.md 做即可，摘要如下）：
 *   1. 建立一份新的 Google 試算表。
 *   2. 上方選單「擴充功能 → Apps Script」，把本檔內容全部貼上存檔。
 *   3. 在 Apps Script 編輯器上方選函式 setup，按「執行」一次
 *      （第一次會要求授權，允許即可），工作表與標題列會自動建立。
 *   4. 右上角「部署 → 新增部署作業 → 網頁應用程式」：
 *      執行身分選「我」，存取權選「任何人」，按部署並複製網址。
 *   5. 把網址貼到網站 app.js 上方的 GAS_URL。
 *
 * 注意：「練習登入碼」只是避免學生登錯帳號、混到別人的成績，
 * 不是保護重要資料的密碼。請學生自訂簡單登入碼，
 * 不要使用其他網站的常用密碼。試算表也請限制分享對象。
 */

var ACCOUNT_SHEET = "學生帳號";
var RECORD_SHEET = "作答紀錄";
var ACCOUNT_HEADERS = ["account", "password", "name", "created"];
var RECORD_HEADERS = [
  "timestamp",
  "account",
  "name",
  "exam_title",
  "score",
  "total_questions",
  "wrong_details",
];

/** 第一次安裝時執行一次：建立兩個工作表與標題列（已存在則不重複建立）。 */
function setup() {
  getOrCreateSheet_(ACCOUNT_SHEET, ACCOUNT_HEADERS);
  getOrCreateSheet_(RECORD_SHEET, RECORD_HEADERS);
}

/** 直接用瀏覽器打開部署網址時顯示的健康檢查訊息，亦支援 ?action=getLeaderboard。 */
function doGet(e) {
  try {
    var action = (e && e.parameter && e.parameter.action) ? String(e.parameter.action).trim() : "";
    if (action === "getLeaderboard") {
      return jsonOutput_(getLeaderboard_());
    }
    return jsonOutput_({
      status: "success",
      message: "國中教育會考練習系統後端運作中（請由網站前端以 POST 呼叫）。",
    });
  } catch (err) {
    return jsonOutput_({ status: "error", message: "伺服器錯誤：" + err.message });
  }
}

/** 前端所有請求都走 POST，body 為 JSON，依 action 分派。 */
function doPost(e) {
  try {
    var payload = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    switch (payload.action) {
      case "register":
        return jsonOutput_(register_(payload));
      case "login":
        return jsonOutput_(login_(payload));
      case "saveRecord":
        return jsonOutput_(saveRecord_(payload));
      case "getHistory":
        return jsonOutput_(getHistory_(payload));
      case "getLeaderboard":
        return jsonOutput_(getLeaderboard_());
      default:
        return jsonOutput_({ status: "error", message: "未知的 action：" + payload.action });
    }
  } catch (err) {
    return jsonOutput_({ status: "error", message: "伺服器錯誤：" + err.message });
  }
}

// ------------------------------------------------------------
// 各 action
// ------------------------------------------------------------

function register_(payload) {
  var account = String(payload.account || "").trim();
  var password = String(payload.password || "").trim();
  var name = String(payload.name || "").trim();
  if (!account || !password || !name) {
    return { status: "error", message: "請完整填寫帳號、練習登入碼與姓名" };
  }
  var lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    if (findAccountRow_(account)) {
      return { status: "error", message: "此帳號已被註冊，請改用其他帳號或直接登入" };
    }
    var sheet = getOrCreateSheet_(ACCOUNT_SHEET, ACCOUNT_HEADERS);
    sheet.appendRow([account, password, name, formatTimestamp_(new Date())]);
    return { status: "success", message: "註冊成功", account: account, name: name };
  } finally {
    lock.releaseLock();
  }
}

function login_(payload) {
  var account = String(payload.account || "").trim();
  var password = String(payload.password || "").trim();
  if (!account || !password) {
    return { status: "error", message: "請輸入帳號與練習登入碼" };
  }
  var row = findAccountRow_(account);
  if (!row || String(row.password) !== password) {
    return { status: "error", message: "帳號或練習登入碼錯誤" };
  }
  return { status: "success", message: "登入成功", account: account, name: row.name };
}

function saveRecord_(payload) {
  var account = String(payload.account || "").trim();
  if (!account || !payload.exam_title) {
    return { status: "error", message: "紀錄資料不完整" };
  }
  var lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    var sheet = getOrCreateSheet_(RECORD_SHEET, RECORD_HEADERS);
    sheet.appendRow([
      payload.timestamp || formatTimestamp_(new Date()),
      account,
      payload.name || "",
      payload.exam_title,
      Number(payload.score) || 0,
      Number(payload.total_questions) || 0,
      JSON.stringify(payload.wrong_details || []),
    ]);
    return { status: "success", message: "紀錄已儲存" };
  } finally {
    lock.releaseLock();
  }
}

function getHistory_(payload) {
  var account = String(payload.account || "").trim();
  if (!account) {
    return { status: "error", message: "缺少帳號" };
  }
  var sheet = getOrCreateSheet_(RECORD_SHEET, RECORD_HEADERS);
  var values = sheet.getDataRange().getValues();
  var records = [];
  for (var i = 1; i < values.length; i++) {
    var row = values[i];
    if (String(row[1]) !== account) continue;
    records.push({
      timestamp: formatTimestamp_(row[0]),
      account: String(row[1]),
      name: String(row[2] || ""),
      exam_title: String(row[3] || ""),
      score: Number(row[4]) || 0,
      total_questions: Number(row[5]) || 0,
      wrong_details: parseWrongDetails_(row[6]),
    });
  }
  records.reverse(); // 最新紀錄在最前面
  return { status: "success", records: records };
}

/** 查詢會考各科與各份試卷前 10 名排行榜（每人同科/同卷取最高分，不回傳密碼與錯題明細）。 */
function getLeaderboard_() {
  var sheet = getOrCreateSheet_(RECORD_SHEET, RECORD_HEADERS);
  var values = sheet.getDataRange().getValues();
  var subjectBest = {};
  var examBest = {};

  for (var i = 1; i < values.length; i++) {
    var row = values[i];
    var acc = String(row[1] || "").trim();
    var name = String(row[2] || "").trim() || acc;
    var examTitle = String(row[3] || "").trim();
    var score = Number(row[4]);
    var totalQ = Number(row[5]) || 0;
    if (!name || !examTitle || isNaN(score)) continue;

    var ts = formatTimestamp_(row[0]);
    var subject = examTitle.replace(/^\d+年(?:國中教育會考)?\s*/, "").trim() || examTitle;
    var studentKey = (acc || name).toLowerCase();
    var entry = {
      name: name,
      score: score,
      total_questions: totalQ,
      exam_title: examTitle,
      subject: subject,
      timestamp: ts,
    };

    if (!subjectBest[subject]) subjectBest[subject] = {};
    var curSub = subjectBest[subject][studentKey];
    if (!curSub || score > curSub.score || (score === curSub.score && ts < curSub.timestamp)) {
      subjectBest[subject][studentKey] = entry;
    }

    if (!examBest[examTitle]) examBest[examTitle] = {};
    var curEx = examBest[examTitle][studentKey];
    if (!curEx || score > curEx.score || (score === curEx.score && ts < curEx.timestamp)) {
      examBest[examTitle][studentKey] = entry;
    }
  }

  function sortTop10_(mapObj) {
    return Object.keys(mapObj)
      .map(function (k) { return mapObj[k]; })
      .sort(function (a, b) {
        if (b.score !== a.score) return b.score - a.score;
        return a.timestamp < b.timestamp ? -1 : (a.timestamp > b.timestamp ? 1 : 0);
      })
      .slice(0, 10);
  }

  var subjectOrder = ["國文", "英文（閱讀）", "英文（聽力）", "數學", "社會", "自然"];
  var subjectKeys = Object.keys(subjectBest).sort(function (a, b) {
    var ia = subjectOrder.indexOf(a);
    var ib = subjectOrder.indexOf(b);
    if (ia === -1 && ib === -1) return a.localeCompare(b);
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });

  var bySubject = {};
  var subjects = [];
  for (var sIdx = 0; sIdx < subjectKeys.length; sIdx++) {
    var sub = subjectKeys[sIdx];
    var top10 = sortTop10_(subjectBest[sub]);
    if (top10.length > 0) {
      bySubject[sub] = top10;
      subjects.push({
        subject: sub,
        championName: top10[0].name,
        championScore: top10[0].score,
        championExam: top10[0].exam_title,
        championTime: top10[0].timestamp,
        participantCount: Object.keys(subjectBest[sub]).length,
      });
    }
  }

  var byExam = {};
  var exams = [];
  var examKeys = Object.keys(examBest).sort().reverse();
  for (var eIdx = 0; eIdx < examKeys.length; eIdx++) {
    var ex = examKeys[eIdx];
    var topEx = sortTop10_(examBest[ex]);
    if (topEx.length > 0) {
      byExam[ex] = topEx;
      exams.push({
        exam_title: ex,
        championName: topEx[0].name,
        championScore: topEx[0].score,
        participantCount: Object.keys(examBest[ex]).length,
      });
    }
  }

  return {
    status: "success",
    updatedAt: formatTimestamp_(new Date()),
    subjects: subjects,
    exams: exams,
    bySubject: bySubject,
    byExam: byExam,
  };
}

// ------------------------------------------------------------
// 工具函式
// ------------------------------------------------------------

function getOrCreateSheet_(name, headers) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
  }
  if (sheet.getLastRow() === 0) {
    sheet.appendRow(headers);
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function findAccountRow_(account) {
  var sheet = getOrCreateSheet_(ACCOUNT_SHEET, ACCOUNT_HEADERS);
  var values = sheet.getDataRange().getValues();
  for (var i = 1; i < values.length; i++) {
    if (String(values[i][0]) === account) {
      return {
        account: String(values[i][0]),
        password: String(values[i][1]),
        name: String(values[i][2] || ""),
        created: values[i][3],
      };
    }
  }
  return null;
}

function parseWrongDetails_(raw) {
  if (!raw) return [];
  if (Object.prototype.toString.call(raw) === "[object Array]") return raw;
  try {
    var parsed = JSON.parse(raw);
    return Object.prototype.toString.call(parsed) === "[object Array]" ? parsed : [];
  } catch (err) {
    return [];
  }
}

function formatTimestamp_(value) {
  if (value instanceof Date) {
    return Utilities.formatDate(value, "Asia/Taipei", "yyyy-MM-dd HH:mm:ss");
  }
  return String(value || "");
}

function jsonOutput_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
