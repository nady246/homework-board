/**
 * שיעורי בית ודפי עבודה מהמודל של בן-גוריון אל Google Sheets.
 * המודל חוסם בקשות מהשרתים של גוגל, ולכן הלפטופ מתחבר למודל ושולח לכאן את רשימת הפריטים.
 * הגיליון בוחר מה מהם שיעורי בית ומתייג כל שורה "להגשה" (קורסי ההגשה, היום רק מד"ח) או "תרגול".
 * הסיסמה של המודל לא מגיעה לכאן בכלל. היא נשמרת רק בלפטופ.
 */

// ---------- הגדרות ----------
// קורסים שבהם שיעורי הבית להגשה. כל השאר מתויגים "תרגול".
var SUBMIT_KEYWORDS = ['משוואות דיפרנציאליות חלקיות', 'מד"ח', 'מדח', 'PDE'];
// מילים בשם של פריט (או של היחידה שבה הוא נמצא) שמסמנות שיעורי בית או דף עבודה.
var HW_KEYWORDS = ['שיעורי בית', 'שעורי בית', 'ש"ב', 'ש.ב', 'תרגיל בית', 'תרגילי בית', 'תרגיל', 'גיליון', 'גליון',
  'דף עבודה', 'דפי עבודה', 'דף תרגיל', 'מטלה', 'מטלת', 'homework', 'hw', 'worksheet', 'assignment',
  'problem set', 'exercise', 'ex.', 'sheet'];
// סוגי פריטים במודל שיכולים להיות שיעורי בית
var HW_MODTYPES = { assign: 1, resource: 1, folder: 1, url: 1, page: 1 };

var SH_HW = 'שיעורי בית';
var SH_LOG = 'לוג';

var MODTYPE_HE = { assign: 'מטלת הגשה', quiz: 'בוחן ממוחשב', workshop: 'הערכת עמיתים', lesson: 'שיעור אינטראקטיבי',
  h5pactivity: 'פעילות אינטראקטיבית', hvp: 'פעילות אינטראקטיבית', scorm: 'יחידת לימוד',
  resource: 'קובץ', folder: 'תיקייה', url: 'קישור', page: 'דף' };
var ACTIVITY_TYPES = { assign: 1, quiz: 1, workshop: 1, lesson: 1, h5pactivity: 1, hvp: 1, scorm: 1 };

// ---------- תפריט ----------
function onOpen() {
  SpreadsheetApp.getUi().createMenu('מודל')
    .addItem('חיבור הלפטופ (כתובת וקוד)', 'showLaptopSetup')
    .addItem('יצירת קוד חיבור חדש', 'newLaptopKey')
    .addToUi();
}

function laptopKey_() {
  var p = PropertiesService.getScriptProperties();
  var k = p.getProperty('laptop_key');
  if (!k) { k = Utilities.getUuid().replace(/-/g, '') + Utilities.getUuid().replace(/-/g, ''); p.setProperty('laptop_key', k); }
  return k;
}

// מנקה את מה שהגרסה הקודמת שמרה (שם משתמש וסיסמה של המודל, והרצה אוטומטית מגוגל)
function cleanupOld_() {
  var u = PropertiesService.getUserProperties();
  ['moodle_user', 'moodle_pw', 'moodle_token'].forEach(function (k) { u.deleteProperty(k); });
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'runSync') ScriptApp.deleteTrigger(t);
  });
}

function showLaptopSetup() {
  cleanupOld_();
  var key = laptopKey_();
  var url = '';
  try { url = ScriptApp.getService().getUrl() || ''; } catch (e) {}
  var esc = function (x) { return String(x).replace(/&/g, '&amp;').replace(/</g, '&lt;'); };
  var html = HtmlService.createHtmlOutput(
    '<div dir="rtl" style="font-family:Arial;font-size:14px">' +
    '<p>את שני הפרטים האלה מדביקים בלפטופ, כשהתוכנה מבקשת אותם בהגדרה. לא לשלוח אותם לאף אחד.</p>' +
    '<p><b>כתובת:</b> העתק מחלון הפריסה (Deploy) את הכתובת של ה-Web app, שמסתיימת ב-/exec.' +
    (url ? '<br><span style="font-size:12px;color:#555">כתובת שגוגל מדווח: ' + esc(url) + '</span>' : '') + '</p>' +
    '<p><b>קוד חיבור:</b><br><input style="width:95%;font-family:monospace" readonly value="' + esc(key) + '" onclick="this.select()"></p>' +
    '</div>').setWidth(460).setHeight(280);
  SpreadsheetApp.getUi().showModalDialog(html, 'חיבור הלפטופ לגיליון');
}

function newLaptopKey() {
  PropertiesService.getScriptProperties().deleteProperty('laptop_key');
  laptopKey_();
  showLaptopSetup();
}

// ---------- קבלת נתונים מהלפטופ ----------
function doPost(e) {
  var out = function (o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); };
  var data;
  try { data = JSON.parse(e.postData.contents); } catch (err) { return out({ ok: false, error: 'bad json' }); }
  var key = PropertiesService.getScriptProperties().getProperty('laptop_key');
  if (!key || data.key !== key) return out({ ok: false, error: 'קוד חיבור שגוי' });
  var lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    if (data.error) { log_('נכשל בלפטופ: ' + String(data.error).slice(0, 300)); return out({ ok: true }); }
    if (data.action === 'set_done') {
      var found = setDone_(data.done || {});
      return out({ ok: true, updated: found, done: doneKeys_() });
    }
    var items = (data.items || []).filter(function (it) {
      return typeof it.hw === 'boolean' ? it.hw : isHomework_(it);
    });
    var perCourse = {};
    (data.courses || []).forEach(function (c) { perCourse[c] = 0; });
    items.forEach(function (it) { perCourse[it.course] = (perCourse[it.course] || 0) + 1; });
    var rows = writeHomework_(items, data.set_done || {});
    var open = rows.filter(function (r) { return r[6] === 'פתוח' || r[6] === 'עבר המועד'; }).length;
    log_('הצליח (' + (data.mode === 'token' ? 'שירות האפליקציה' : 'כניסה דרך האתר') + '): ' + rows.length +
      ' שיעורי בית, ' + open + ' מטלות פתוחות. לפי קורס: ' +
      Object.keys(perCourse).map(function (k) { return k + ' ' + perCourse[k]; }).join(', ') +
      ((data.failed || []).length ? '. לא נקרא התוכן של: ' + data.failed.join(', ') : ''));
    return out({ ok: true, homework: rows.length,
      done: rows.filter(function (r) { return r[0] === true; }).map(function (r) { return r[9]; }) });
  } finally {
    lock.releaseLock();
  }
}

// ---------- זיהוי שיעורי בית ----------
function hasWord_(text, words) {
  var t = ' ' + String(text || '').toLowerCase() + ' ';
  return words.some(function (w) {
    w = w.toLowerCase();
    if (/^[a-z.]+$/.test(w)) {   // מילה באנגלית: רק כמילה שלמה (כדי ש-hw לא יתפוס כל דבר)
      return new RegExp('(^|[^a-z])' + w.replace(/\./g, '\\.') + '(?![a-z])').test(t);
    }
    return t.indexOf(w) >= 0;
  });
}

function isSubmit_(course) { return hasWord_(course, SUBMIT_KEYWORDS); }

// האם פריט הוא שיעורי בית או דף עבודה
function isHomework_(it) {
  // the laptop app already decided (it also knows quizzes and other Moodle activities)
  if (typeof it.hw === 'boolean') return it.hw;
  if (!HW_MODTYPES[it.modname]) return false;
  if (it.modname === 'assign') return true;
  if (hasWord_(it.name, ['פתרון', 'פתרונות', 'solution', 'solutions'])) return false;
  if (hasWord_(it.name, ['תרגול', 'הרצאה', 'סילבוס', 'מבחן', 'בחינה', 'lecture', 'syllabus'])
      && !hasWord_(it.name, ['שיעורי בית', 'תרגיל בית', 'homework', 'hw'])) return false;
  return hasWord_(it.name, HW_KEYWORDS) || hasWord_(it.section, HW_KEYWORDS);
}

// ---------- גיליון ----------
function sheet_(name, headers) {
  var ss = SpreadsheetApp.getActive();
  var sh = ss.getSheetByName(name) || ss.insertSheet(name);
  if (sh.getLastRow() === 0) {
    sh.appendRow(headers); sh.setFrozenRows(1); sh.getRange(1, 1, 1, headers.length).setFontWeight('bold');
    sh.setRightToLeft(true);
  }
  return sh;
}

function fmtDate_(sec) {
  return sec ? new Date(sec * 1000) : '';
}

function writeHomework_(items, overrides) {
  var headers = ['בוצע', 'קורס', 'להגשה?', 'שם', 'סוג', 'מועד הגשה', 'מצב', 'קישור', 'נוסף לרשימה', 'מזהה'];
  var sh = sheet_(SH_HW, headers);
  var done = {}, first = {};
  if (sh.getLastRow() > 1) {
    sh.getRange(2, 1, sh.getLastRow() - 1, 10).getValues().forEach(function (r) {
      if (!r[9]) return;
      done[r[9]] = r[0] === true;
      if (r[8]) first[r[9]] = r[8];
    });
    sh.getRange(2, 1, sh.getLastRow() - 1, sh.getLastColumn()).clearContent().clearDataValidations();
  }
  Object.keys(overrides || {}).forEach(function (k) { done[k] = overrides[k] === true; });
  var now = Date.now() / 1000, today = new Date();
  var rows = items.map(function (it) {
    var key = 'cm:' + it.cmid, state = '';
    if (ACTIVITY_TYPES[it.modname]) {
      if (it.event) state = it.event.overdue ? 'עבר המועד' : 'פתוח';
      else if (it.due && it.due < now) state = 'נסגר';
      else state = it.modname === 'assign' ? 'הוגש או לא דורש פעולה' : 'הושלם או לא דורש פעולה';
    }
    var submit = typeof it.submit === 'boolean' ? it.submit : isSubmit_(it.course);
    return [done[key] === true, it.course, submit ? 'להגשה' : 'תרגול', it.name,
      MODTYPE_HE[it.modname] || it.modname, fmtDate_(it.due), state, it.url, first[key] || today, key];
  });
  rows.sort(compareRows_);
  putRows_(sh, rows);
  return rows;
}

// סדר ברירת המחדל: מה שבוצע יורד לתחתית, אחר כך להגשה קודם, לפי קורס, החדשים למעלה
function compareRows_(a, b) {
  if ((a[0] === true) !== (b[0] === true)) return a[0] === true ? 1 : -1;
  if (a[2] !== b[2]) return a[2] === 'להגשה' ? -1 : 1;
  if (a[1] !== b[1]) return a[1] < b[1] ? -1 : 1;
  var fa = a[8] ? new Date(a[8]).getTime() : 0, fb = b[8] ? new Date(b[8]).getTime() : 0;
  var da = a[5] ? new Date(a[5]).getTime() : 9e15, db = b[5] ? new Date(b[5]).getTime() : 9e15;
  return (fb - fa) || (da - db);
}

function putRows_(sh, rows) {
  if (!rows.length) return;
  sh.getRange(2, 1, rows.length, 10).setValues(rows);
  sh.getRange(2, 1, rows.length, 1).insertCheckboxes();
  sh.getRange(2, 6, rows.length, 1).setNumberFormat('dd/MM HH:mm');
  sh.getRange(2, 9, rows.length, 1).setNumberFormat('dd/MM');
}

function resortHomework_() {
  var sh = SpreadsheetApp.getActive().getSheetByName(SH_HW);
  if (!sh || sh.getLastRow() < 3) return;
  var rows = sh.getRange(2, 1, sh.getLastRow() - 1, 10).getValues().filter(function (r) { return r[9]; });
  rows.sort(compareRows_);
  putRows_(sh, rows);
}

// סימון "בוצע" מהאפליקציה: {'cm:123': true}
function setDone_(map) {
  var sh = SpreadsheetApp.getActive().getSheetByName(SH_HW);
  if (!sh || sh.getLastRow() < 2) return 0;
  var rng = sh.getRange(2, 1, sh.getLastRow() - 1, 10), vals = rng.getValues(), n = 0;
  vals.forEach(function (r) { if (r[9] && map.hasOwnProperty(r[9])) { r[0] = map[r[9]] === true; n++; } });
  if (n) { rng.setValues(vals); resortHomework_(); }
  return n;
}

function doneKeys_() {
  var sh = SpreadsheetApp.getActive().getSheetByName(SH_HW);
  if (!sh || sh.getLastRow() < 2) return [];
  return sh.getRange(2, 1, sh.getLastRow() - 1, 10).getValues()
    .filter(function (r) { return r[9] && r[0] === true; }).map(function (r) { return r[9]; });
}

// כשמסמנים "בוצע" בגיליון, השורה יורדת לתחתית
function onEdit(e) {
  try {
    var sh = e.range.getSheet();
    if (sh.getName() !== SH_HW || e.range.getColumn() !== 1 || e.range.getRow() < 2) return;
    resortHomework_();
  } catch (err) {}
}

function log_(msg) {
  var sh = sheet_(SH_LOG, ['זמן', 'הודעה']);
  sh.insertRowsAfter(1, 1);
  sh.getRange(2, 1, 1, 2).setValues([[new Date(), msg]]);
  if (sh.getLastRow() > 200) sh.deleteRows(201, sh.getLastRow() - 200);
}
