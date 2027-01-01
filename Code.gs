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
// מצב של מטלה שנמחקה או הוסתרה במודל. השורה וההערות שלה נשארות, ומי שרוצה מוחק את השורה ביד.
var REMOVED = 'הוסרה מהמודל';
var NOT_HW = 'לא שיעורי בית';
var NO_COURSE = 'הקורס לא ברשימה במודל';
// כמה זמן ריצה אחת עובדת לפני שהיא שומרת איפה עצרה. גוגל עוצר אחרי 6 דקות, אבל האפליקציה מחכה לתשובה רק 2 דקות.
var RUN_MS = 80000;
var BATCH = 50;   // כמה נוסחאות והערות תא נכתבות בין בדיקה לבדיקה של השעון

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
  var stop = Date.now() + RUN_MS;
  var lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    if (data.error) { log_('נכשל בלפטופ: ' + String(data.error).slice(0, 300)); return out({ ok: true }); }
    if (!resumeJob_(stop)) {
      // האפליקציה רואה שהגיליון לא עודכן, שומרת אצלה את הסימונים ושולחת הכול שוב בסנכרון הבא
      log_('השלמת הנוסחאות והערות התא עוד לא הסתיימה. היא תמשיך מאותו מקום בסנכרון הבא.');
      return out({ ok: false, error: 'partial' });
    }
    if (data.action === 'set_done') {
      var found = setDone_(data.done || {}, stop);
      return out({ ok: true, updated: found, done: doneKeys_() });
    }
    var items = (data.items || []).filter(function (it) {
      return typeof it.hw === 'boolean' ? it.hw : isHomework_(it);
    });
    var perCourse = {};
    (data.courses || []).forEach(function (c) { perCourse[c] = 0; });
    items.forEach(function (it) { perCourse[it.course] = 0; });
    var rows = writeHomework_(items, data.set_done || {}, data.failed || [], data, stop);
    var notDone = 0, removed = 0;
    rows.forEach(function (r) {
      if (isGone_(r)) removed++;
      else if (r[0] !== true) {
        notDone++;
        perCourse[r[1]] = (perCourse[r[1]] || 0) + 1;
      }
    });
    log_('הצליח (' + (data.mode === 'token' ? 'שירות האפליקציה' : 'כניסה דרך האתר') + '): ' + (rows.length - removed) +
      ' שיעורי בית, ' + notDone + ' לא בוצעו. לפי קורס: ' +
      Object.keys(perCourse).map(function (k) { return k + ' ' + perCourse[k]; }).join(', ') +
      (removed ? '. נשמרו ' + removed + ' שורות של מטלות שכבר לא ברשימה' : '') +
      (hasJob_() ? '. חלק מהנוסחאות והערות התא יושלמו בסנכרון הבא' : '') +
      ((data.failed || []).length ? '. לא נקרא התוכן של: ' + data.failed.join(', ') : ''));
    return out({ ok: true, homework: rows.length, keys: rows.map(function (r) { return r[9]; }),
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

// failed: קורסים שלא נקראו הפעם. השורות שלהם נשארות כמו שהן, עם הסימונים.
// data: כל מה שנקרא מהמודל, גם פריטים שאינם שיעורי בית. מטלה בגיליון שהקורס שלה נקרא והיא לא שם הוסרה מהמודל:
// היא מסומנת ולא נמחקת.
function writeHomework_(items, overrides, failed, data, stop) {
  var headers = ['בוצע', 'קורס', 'להגשה?', 'שם', 'סוג', 'מועד הגשה', 'מצב', 'קישור', 'נוסף לרשימה', 'מזהה'];
  var sh = sheet_(SH_HW, headers);
  var done = {}, first = {}, kept = [], sent = {}, inMoodle = {};
  items = items.filter(function (it) { var k = 'cm:' + it.cmid, isNew = !sent[k]; sent[k] = true; return isNew; });
  (data.items || []).forEach(function (it) { inMoodle['cm:' + it.cmid] = true; });
  var table = readTable_(sh);
  table.tasks.forEach(function (t) {
    var r = t.row;
    done[r[9]] = r[0] === true;
    if (r[8]) first[r[9]] = r[8];
    if (sent[r[9]]) return;
    if (failed.indexOf(r[1]) < 0) {
      if (inMoodle[r[9]] && !hasNote_(t)) return;   // נשארה במודל, אבל כבר לא מזוהה כשיעורי בית
      r[6] = inMoodle[r[9]] ? NOT_HW : data.courses && data.courses.indexOf(r[1]) < 0 ? NO_COURSE : REMOVED;
    }
    kept.push(r);
  });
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
  kept.forEach(function (r) { r[0] = done[r[9]] === true; rows.push(r); });
  rows.sort(compareRows_);
  putRows_(sh, rows, table, stop);
  return rows;
}

function isGone_(r) { return r[6] === REMOVED || r[6] === NOT_HW || r[6] === NO_COURSE; }

// סדר ברירת המחדל: מה שבוצע יורד לתחתית, מעליו מה שהוסר מהמודל, אחר כך להגשה קודם, לפי קורס, החדשים למעלה
function compareRows_(a, b) {
  if ((a[0] === true) !== (b[0] === true)) return a[0] === true ? 1 : -1;
  if (isGone_(a) !== isGone_(b)) return isGone_(a) ? 1 : -1;
  if (a[2] !== b[2]) return a[2] === 'להגשה' ? -1 : 1;
  if (a[1] !== b[1]) return a[1] < b[1] ? -1 : 1;
  var fa = a[8] ? new Date(a[8]).getTime() : 0, fb = b[8] ? new Date(b[8]).getTime() : 0;
  var da = a[5] ? new Date(a[5]).getTime() : 9e15, db = b[5] ? new Date(b[5]).getTime() : 9e15;
  return (fb - fa) || (da - db);
}

// טקסט ממודל שמתחיל ב-= + - @ היה הופך לנוסחה בגיליון: גרש בהתחלה משאיר אותו טקסט
function plain_(v) {
  return (typeof v === 'string' && /^[=+\-@\t\r]/.test(v)) ? "'" + v : v;
}

// מה שהמשתמש כתב כטקסט נשאר טקסט: בלי הגרש גוגל היה הופך 007 למספר, ו-1/2 לתאריך
function user_(v) {
  return typeof v === 'string' && !/^https?:/i.test(v) && /\d|^(true|false)$/i.test(v) ? "'" + v : plain_(v);
}

// האם נוסחה בכותרת עשויה למלא את כל העמודה (כמו ARRAYFORMULA). בעמודה כזאת לא כותבים בכלל.
// ספירה או סכום, ונוסחה בלי טווח, נותנות ערך אחד, ומה שמתחתיהן הוא הערות רגילות.
function fills_(f) {
  if (!f) return false;
  f = f.replace(/"[^"]*"/g, '');      // נקודתיים בתוך טקסט אינן טווח
  if (/\{|(ARRAY\w*|MAP|BYROW|BYCOL|SCAN|LAMBDA|FILTER|QUERY|SORTN?|UNIQUE|SEQUENCE|IMPORT\w+|FLATTEN|SPLIT|TRANSPOSE|[VH]STACK|TOCOL|CHOOSE\w+|WRAP\w+|LET|INDEX|OFFSET|INDIRECT)\s*\(/i.test(f)) return true;
  return f.indexOf(':') >= 0 && !/^=\s*&?\s*(IF\s*\(\s*)?(COUNT\w*|SUM\w*|AVERAGE\w*|MAX|MIN)\s*\(/i.test(f);
}

// קורא את כל הטבלה: המטלות, מה שהמשתמש כתב לידן (עמודה K והלאה, והערות תא בכל עמודה), ושורות שלו בלי מזהה.
// כל הערה נקשרת למזהה המטלה (עמודה J) ולא למספר השורה.
// נוסחה נשמרת כ-{f: ...} בכתיב יחסי (R1C1), כדי שתמשיך להתייחס לשורה שלה גם כשהשורה זזה.
function readTable_(sh) {
  var n = Math.max(0, sh.getLastRow() - 1), w = Math.max(10, sh.getLastColumn()), rowsMax = sh.getMaxRows() - 1;
  // הערת תא יכולה להיות גם בעמודה או בשורה ריקה, שגוגל לא סופר כתאים בשימוש
  var cellNotes = rowsMax > 0 ? sh.getRange(2, 1, rowsMax, Math.max(w, sh.getMaxColumns())).getNotes() : [];
  cellNotes.forEach(function (r, i) {
    for (var c = r.length; c > 0; c--) if (r[c - 1]) { w = Math.max(w, c); n = Math.max(n, i + 1); break; }
  });
  var t = { n: n, w: w, tasks: [], own: [], byId: {}, auto: [], was: [] };
  if (!n) return t;
  // עמודה שנוסחה בכותרת ממלאת אותה מתעדכנת לבד: לא כותבים בה, והערכים שלה לא נחשבים לשורה של המשתמש
  if (w > 10) t.auto = sh.getRange(1, 11, 1, w - 10).getFormulas()[0].map(fills_);
  var rng = sh.getRange(2, 1, n, w), fx = rng.getFormulasR1C1();
  rng.getValues().forEach(function (r, i) {
    var marks = cellNotes[i].slice(0, w);
    var x = { i: i, row: r.slice(0, 10), marks: marks.some(String) ? marks : null,
      cells: r.map(function (v, c) { return t.auto[c - 10] ? '' : fx[i][c] ? { f: fx[i][c] } : c > 9 || !r[9] ? user_(v) : plain_(v); }) };
    t.was.push({ cells: x.cells, marks: x.marks });
    var id = r[9], twin = id && t.byId.hasOwnProperty(id) ? t.byId[id] : null;
    if (twin) {   // שורה ששוכפלה ביד: מטלה מופיעה פעם אחת, ושום הערה לא נמחקת
      if (r[0] === true) twin.row[0] = true;
      if (!hasNote_(x)) return;
      if (hasNote_(twin)) { x.cells = x.cells.slice(); x.cells[9] = ''; t.own.push(x); }
      else { twin.cells = x.cells; twin.marks = x.marks; }
    } else if (id) {
      t.byId[id] = x;
      t.tasks.push(x);
    } else if (x.marks || x.cells.some(isFull_)) t.own.push(x);
  });
  return t;
}

function isFull_(v) { return v !== undefined && v !== '' && v !== false; }

// האם המשתמש כתב משהו ליד המטלה
function hasNote_(x) { return !!x.marks || x.cells.slice(10).some(isFull_); }

function isDate_(v) { return Object.prototype.toString.call(v) === '[object Date]'; }

function sameCell_(a, b) {
  if (a && b && a.f && b.f) return a.f === b.f;
  if (isDate_(a) && isDate_(b)) return Math.abs(a.getTime() - b.getTime()) < 1000;
  return a === b || (typeof a !== typeof b && !isDate_(a) && !isDate_(b) && !(a && a.f) && !(b && b.f) && String(a) === String(b));
}

// מסדר את הטבלה מחדש: המטלות, כל אחת עם ההערות שלה, ואחריהן השורות של המשתמש.
// הערכים של כל הטבלה, עם המזהים, נכתבים בפעולה אחת, ולכן אין רגע שבו הערה ליד מטלה לא שלה.
// נוסחאות והערות תא אי אפשר לכתוב באותה פעולה. הן נשמרות קודם ביומן לפי מזהה המטלה, וכל ריצה משלימה ממנו רק מה שחסר.
function putRows_(sh, rows, t, stop) {
  var blank = [], c;
  for (c = 10; c < t.w; c++) blank.push('');
  var all = rows.map(function (r) {
    var x = t.byId.hasOwnProperty(r[9]) ? t.byId[r[9]] : null;
    return { cells: r.map(plain_).concat(x ? x.cells.slice(10) : blank), marks: x ? x.marks : null };
  }).concat(t.own);
  var same = all.length === t.n && all.every(function (x, i) {
    var o = t.was[i];
    return JSON.stringify(x.marks) === JSON.stringify(o.marks) && x.cells.every(function (v, k) { return sameCell_(v, o.cells[k]); });
  });
  if (same) { formatRows_(sh, rows.length); return; }
  // מימין לעמודה שהכותרת ממלאת אי אפשר לכתוב באותה פעולה, ולכן גם הערכים שם עוברים דרך היומן
  var wide = t.auto.indexOf(true) < 0 ? t.w : 10 + t.auto.indexOf(true);
  var job = [], total = Math.max(all.length, t.n), values = [];
  all.forEach(function (x, i) {
    var e = { id: i < rows.length ? rows[i][9] : '', i: i, f: {}, m: {}, a: {} }, any = false;
    x.cells.forEach(function (v, k) {
      if (v && v.f) e.f[k] = v.f;
      else if (k > wide && isFull_(v)) e.a[k] = isDate_(v) ? { d: v.getTime() } : v;
      else return;
      any = true;
    });
    (x.marks || []).forEach(function (m, k) { if (m) { e.m[k] = m; any = true; } });
    if (!e.id) e.cells = x.cells.map(function (v, k) { return k > wide || (v && v.f) ? '' : v; });
    if (any) job.push(e);
  });
  if (job.length && !saveJob_(job)) stop = Infinity;      // גדול מדי ליומן: כותבים הכול בבת אחת
  if (total + 1 > sh.getMaxRows()) sh.insertRowsAfter(sh.getMaxRows(), total + 1 - sh.getMaxRows());
  if (t.n) sh.getRange(2, 1, t.n, 10).clearDataValidations();
  if (t.was.some(function (x) { return x.marks; })) sh.getRange(2, 1, t.n, t.w).clearNote();
  for (c = wide; t.n && c < t.w; c++) if (!t.auto[c - 10]) sh.getRange(2, c + 1, t.n, 1).clearContent();
  for (var i = 0; i < total; i++) {
    var r = [];
    for (c = 0; c < wide; c++) { var v = i < all.length ? all[i].cells[c] : ''; r.push(v && v.f ? '' : v); }
    values.push(r);
  }
  sh.getRange(2, 1, total, wide).setValues(values);
  formatRows_(sh, rows.length);
  SpreadsheetApp.flush();
  if (job.length) fill_(sh, job, stop, false);
}

function formatRows_(sh, n) {
  if (!n) return;
  sh.getRange(2, 1, n, 1).insertCheckboxes();
  sh.getRange(2, 6, n, 1).setNumberFormat('dd/MM HH:mm');
  sh.getRange(2, 9, n, 1).setNumberFormat('dd/MM');
}

// ---------- יומן: נוסחאות והערות תא שעוד לא נכתבו ----------
// משווה את היומן למה שיש עכשיו בגיליון, לפי מזהה המטלה, ומחזיר מה חסר. מה שהמשתמש כתב בינתיים לא נדרס.
function missing_(job, t) {
  var out = [], used = {}, next = t.n;
  var tidy = function (m) { return m.replace(/\s+/g, ' ').trim(); };
  var at = function (e, x) {
    Object.keys(e.f).forEach(function (c) { if (!isFull_(x.cells[c])) out.push({ r: x.i + 2, c: +c + 1, f: e.f[c] }); });
    Object.keys(e.m).forEach(function (c) {
      var now = (x.marks && x.marks[c]) || '';
      if (tidy(now).indexOf(tidy(e.m[c])) < 0) out.push({ r: x.i + 2, c: +c + 1, m: now ? e.m[c] + '\n' + now : e.m[c] });
    });
    Object.keys(e.a).forEach(function (c) {
      var v = e.a[c];
      if (!isFull_(x.cells[c])) out.push({ r: x.i + 2, c: +c + 1, v: v && v.d !== undefined ? new Date(v.d) : v });
    });
  };
  var find = function (e, test) {
    var hit = t.own.filter(function (x) {
      return !used[x.i] && test(e.cells.map(function (v, c) { return [v, x.cells[c] === undefined ? '' : x.cells[c], e.f[c], e.a[c] !== undefined]; }));
    })[0];
    if (hit) used[hit.i] = true;
    return hit;
  };
  // שורות של המשתמש, בלי מזהה: לפי תוכן זהה, ואם המשתמש ערך אותן בינתיים, לפי תא אחד שנשאר
  var own = job.filter(function (e) { return !e.id; });
  var hits = own.map(function (e) {
    return find(e, function (p) {
      return p.every(function (q) { return q[3] ? true : q[2] ? !isFull_(q[1]) || q[1].f === q[2] : (!isFull_(q[0]) && !isFull_(q[1])) || sameCell_(q[0], q[1]); });
    });
  }).map(function (hit, k) {
    return hit || find(own[k], function (p) { return p.some(function (q) { return isFull_(q[0]) && sameCell_(q[0], q[1]); }); });
  });
  job.forEach(function (e) { if (e.id && t.byId.hasOwnProperty(e.id)) at(e, t.byId[e.id]); });
  own.forEach(function (e, k) {
    if (hits[k]) { at(e, hits[k]); return; }
    // רק נוסחאות או הערות תא היו בה, ולכן היא ריקה עכשיו: חוזרת פעם אחת, למקום שלה אם הוא פנוי, אחרת לסוף
    if (e.made === undefined) {
      var free = !t.was[e.i] || (!t.was[e.i].marks && !t.was[e.i].cells.some(isFull_));
      e.made = free ? e.i : next++;
    }
    var now = t.was[e.made] || { cells: [] }, x = { i: e.made, cells: now.cells, marks: now.marks };
    e.cells.forEach(function (v, c) { if (isFull_(v) && !isFull_(x.cells[c])) out.push({ r: x.i + 2, c: c + 1, v: v }); });
    at(e, x);
  });
  return out;
}

// משלים את מה שחסר, מנה אחרי מנה. לפני כל מנה קוראים את הגיליון מחדש, כי ייתכן ששורות זזו.
// כשנגמר הזמן מחזיר false, והיומן נשאר לריצה הבאה. לפחות מנה אחת נכתבת בכל ריצה.
function fill_(sh, job, stop, asText) {
  for (var before = Infinity; ; ) {
    var todo = missing_(job, readTable_(sh));
    if (!todo.length) break;
    if (before < Infinity && Date.now() > stop) { jobTries_(0); return false; }
    if (todo.length >= before) throw new Error('journal: no progress');
    before = todo.length;
    var part = todo.slice(0, BATCH), low = Math.max.apply(null, part.map(function (x) { return x.r; }));
    if (low > sh.getMaxRows()) sh.insertRowsAfter(sh.getMaxRows(), low - sh.getMaxRows());
    part.forEach(function (x) {
      var cell = sh.getRange(x.r, x.c);
      if (x.m) cell.setNotes([[x.m]]);
      else if (!x.f) cell.setValues([[x.v]]);
      else if (asText) {
        try { cell.setFormulaR1C1(x.f); SpreadsheetApp.flush(); } catch (err) { cell.setValues([["'" + x.f]]); }
      } else cell.setFormulaR1C1(x.f);
    });
    SpreadsheetApp.flush();       // בלי זה גוגל דוחה את הכתיבה, והיומן היה נמחק לפניה
  }
  PropertiesService.getScriptProperties().deleteProperty('job');
  return true;
}

function hasJob_() { return !!PropertiesService.getScriptProperties().getProperty('job'); }

function jobTries_(k) {
  var p = PropertiesService.getScriptProperties(), raw = p.getProperty('job');
  if (raw) p.setProperty('job', JSON.stringify({ n: JSON.parse(raw).n, tries: k }));
}

// ערך במאפיינים מוגבל ל-9KB, לכן היומן מחולק. הכותרת 'job' נכתבת אחרונה: בלעדיה היומן לא קיים.
function saveJob_(job) {
  var p = PropertiesService.getScriptProperties(), parts = {}, n = 0;
  var s = JSON.stringify(job.map(function (e) {
    return e.cells ? { id: e.id, i: e.i, f: e.f, m: e.m, a: e.a, cells: e.cells.map(function (v) { return isDate_(v) ? { d: v.getTime() } : v; }) } : e;
  })).replace(/[\ud800-\udfff]/g, function (x) { return '\\u' + x.charCodeAt(0).toString(16); });
  for (var i = 0; i < s.length; i += 3000) parts['job' + n++] = s.slice(i, i + 3000);
  try {
    p.setProperties(parts);
    for (i = n; p.getProperty('job' + i) !== null; i++) p.deleteProperty('job' + i);
    p.setProperty('job', JSON.stringify({ n: n, tries: 0 }));
    return true;
  } catch (e) {
    p.deleteProperty('job');
    return false;
  }
}

// ממשיך כתיבה שנעצרה בריצה קודמת. מחזיר false אם גם עכשיו לא הספיק.
function resumeJob_(stop) {
  var p = PropertiesService.getScriptProperties(), raw = p.getProperty('job');
  if (!raw) return true;
  var sh = SpreadsheetApp.getActive().getSheetByName(SH_HW), h, job;
  try {
    h = JSON.parse(raw);
    var s = '';
    for (var i = 0; i < h.n; i++) s += p.getProperty('job' + i);
    job = JSON.parse(s);
  } catch (e) { job = null; }
  if (!sh || !job || h.tries >= 8) {      // הגיליון נמחק, או שההמשך נכשל שוב ושוב: לא נתקעים עליו
    p.deleteProperty('job');
    log_('השלמה של נוסחאות והערות תא בוטלה אחרי שנכשלה שוב ושוב.');
    return true;
  }
  jobTries_(h.tries + 1);
  job.forEach(function (e) {
    if (e.cells) e.cells = e.cells.map(function (v) { return v && v.d !== undefined ? new Date(v.d) : v; });
  });
  return fill_(sh, job, stop, h.tries >= 5);      // נוסחה שגוגל מסרב לה שוב ושוב נשמרת כטקסט
}

function resortHomework_(stop) {
  var sh = SpreadsheetApp.getActive().getSheetByName(SH_HW);
  if (!sh || sh.getLastRow() < 3) return;
  var t = readTable_(sh), rows = t.tasks.map(function (x) { return x.row; });
  rows.sort(compareRows_);
  putRows_(sh, rows, t, stop);
}

// סימון "בוצע" מהאפליקציה: {'cm:123': true}
function setDone_(map, stop) {
  var sh = SpreadsheetApp.getActive().getSheetByName(SH_HW);
  if (!sh || sh.getLastRow() < 2) return 0;
  var t = readTable_(sh), n = 0, rows = t.tasks.map(function (x) {
    if (map.hasOwnProperty(x.row[9])) { x.row[0] = map[x.row[9]] === true; n++; }
    return x.row;
  });
  if (n) { rows.sort(compareRows_); putRows_(sh, rows, t, stop); }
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
  var lock = null;
  try {
    var stop = Date.now() + 20000;         // טריגר פשוט מוגבל ל-30 שניות
    var sh = e.range.getSheet();
    if (sh.getName() !== SH_HW || e.range.getColumn() !== 1 || e.range.getRow() < 2) return;
    var l = LockService.getScriptLock();   // לא מסדרים מחדש בזמן שסנכרון כותב
    if (!l.tryLock(15000)) return;
    lock = l;
    if (resumeJob_(stop)) resortHomework_(stop);
  } catch (err) {
  } finally {
    if (lock) { SpreadsheetApp.flush(); lock.releaseLock(); }
  }
}

function log_(msg) {
  var sh = sheet_(SH_LOG, ['זמן', 'הודעה']);
  sh.insertRowsAfter(1, 1);
  sh.getRange(2, 1, 1, 2).setValues([[new Date(), plain_(msg)]]);
  if (sh.getLastRow() > 200) sh.deleteRows(201, sh.getLastRow() - 200);
}
