# לוח שיעורי בית | Homework Board

> [!IMPORTANT]
> **For Ben-Gurion University of the Negev students only.** The app works only with moodle.bgu.ac.il and needs a university Moodle account. **It is not an official app**, and it is not affiliated with or endorsed by the university or Moodle.

<div dir="rtl">

> **האפליקציה מיועדת רק לסטודנטים של אוניברסיטת בן-גוריון בנגב.** היא עובדת רק מול moodle.bgu.ac.il, ונדרש חשבון Moodle של האוניברסיטה. **זו לא אפליקציה רשמית**, והיא לא שייכת לאוניברסיטה או ל-Moodle ולא אושרה על ידן.

</div>

[![Demo video, 20 seconds](docs/demo-poster.jpg)](../../releases/download/demo-video/homework-demo.mp4)

*Click the picture for a 20-second demo. The assignments in it are made up. | לחיצה על התמונה פותחת סרטון הדגמה. המטלות בו מומצאות.*

[English](#english) | [עברית](#עברית)

---

## English

**Every assignment from Ben-Gurion University's Moodle, in one list on your computer.** The interface is in Hebrew.

### Links

- **Install:** [Microsoft Store](https://apps.microsoft.com/detail/9PN7DCBZM9XM) (free, available in Israel)
- **Privacy:** [privacy policy and terms of use](https://sites.google.com/view/homeworkboard)
- **Support:** through GitHub

### What it does

- **Collects assignments from every course:** exercises, worksheets, submissions and computerized quizzes. It scans the course content, not just the calendar.
- **Shows what is urgent:** the due date when there is one, and whether the task is for submission or practice.
- **Helps you keep track:** mark tasks as done, filter by course, search, and add tasks of your own.
- **Desktop widget:** upcoming tasks stay in view.
- **Optional automatic refresh:** every 3 hours and when you sign in to Windows.
- **Optional Google Sheet sync:** to a sheet in your own account, so you can check tasks from your phone.

### Technical details

- **Core:** Python. It signs in to Moodle, reads the courses and saves the list on the computer.
- **Interface and widget:** HTML, CSS and JavaScript, served by a local server that runs only on the computer itself (127.0.0.1) and needs a random key created at each start.
- **Password storage:** Windows Credential Manager. The password is sent only to the university's Moodle server.
- **Sheet sync:** a Google Apps Script that the user installs in their own account.
- **Packaging:** MSIX, for the Microsoft Store.
- **Requirements:** Windows 10 version 1809 or later, or Windows 11, on a 64-bit (x64) computer.

### Folder layout

- `MoodleHomework.py`: the whole app: Moodle sign-in and scan, the local server, the windows, the automatic refresh and the sheet sync.
- `ui.html`, `widget.html`, `guide.html`: the main window, the desktop widget and the in-app guide.
- `Code.gs`: the Google Apps Script for the optional sheet sync.
- `msix/`: the Store package manifest, its logos, and the script that fills in the manifest.
- `build_exe.bat`, `build_msix.bat`, `test_msix.bat`: the build and test-install scripts.
- `friend/`: an installer for sharing the single-file version outside the Store.

### Build steps

On Windows, with Python 3 installed:

1. **Run from source:** `run_without_exe.bat`. It installs missing Python packages and opens the app.
2. **Single file:** `build_exe.bat` creates `MoodleHomework.exe` with PyInstaller.
3. **Store package:** `build_msix.bat` builds the app, runs its self-test and creates `MoodleHomework.msix`. It needs Python 3.9 or later and the Windows SDK.
4. **Test install:** `test_msix.bat` installs the package build on this computer. It needs Developer Mode. `test_msix.bat remove` removes it.

### Maintenance and liability

**I maintain this project at my own discretion.** There is no commitment to updates, fixes, support or the project's future.

**It is provided as is, and you use it at your own risk.** As far as the law allows, I am not responsible for anything that may happen because of it or in connection with it, including damage, lost data, missing assignments, late submissions or grades. Always check assignments and due dates on Moodle itself.

### License

- **Personal use, no profit:** you may use, change, remix and share the code under the [Personal Noncommercial License 1.0](LICENSE.md).
- **For profit, or for the benefit of any organization:** only with a separate written agreement with me. When there is revenue, it includes a share for me. See [COMMERCIAL-USE.md](COMMERCIAL-USE.md).

The code is source-available, not open source in the usual sense. Third-party components keep their own licenses. The Store version is subject to the Store's terms and the terms of use linked above.

---

<div dir="rtl">

## עברית

**כל המטלות מה-Moodle של אוניברסיטת בן-גוריון, ברשימה אחת על המחשב.**

### קישורים

- **להתקנה:** [לוח שיעורי בית ב-Microsoft Store](https://apps.microsoft.com/detail/9PN7DCBZM9XM) (חינם, זמין בישראל)
- **פרטיות:** [מדיניות הפרטיות ותנאי השימוש](https://sites.google.com/view/homeworkboard)
- **תמיכה:** through GitHub

### מה האפליקציה עושה

- **אוספת מטלות מכל הקורסים:** תרגילים, דפי עבודה, מטלות הגשה ובחנים ממוחשבים. היא סורקת את תוכן הקורסים ולא רק את לוח השנה.
- **מראה מה דחוף:** תאריך הגשה כשיש כזה, וסימון אם המטלה להגשה או לתרגול.
- **עוזרת לעקוב:** סימון מטלה כבוצעה, סינון לפי קורס, חיפוש והוספת מטלות משלך.
- **ווידג'ט לשולחן העבודה:** המטלות הקרובות נשארות מול העיניים.
- **מתעדכנת לבד, אם רוצים:** כל 3 שעות ובכניסה ל-Windows.
- **מסתנכרנת לגיליון Google, אם רוצים:** הגיליון נמצא בחשבון שלך, וכך אפשר לבדוק מטלות גם מהטלפון.

### פירוט טכני

- **הליבה:** Python. היא מתחברת ל-Moodle, קוראת את הקורסים ושומרת את הרשימה במחשב.
- **הממשק והווידג'ט:** HTML, CSS ו-JavaScript, דרך שרת מקומי שפועל רק במחשב עצמו (127.0.0.1) ודורש מפתח אקראי שנוצר בכל הפעלה.
- **שמירת הסיסמה:** במנהל האישורים של Windows. הסיסמה נשלחת רק לשרת ה-Moodle של האוניברסיטה.
- **הסנכרון לגיליון:** סקריפט Google Apps Script שהמשתמש מתקין בחשבון שלו.
- **האריזה:** חבילת MSIX ל-Microsoft Store.
- **הדרישות:** מחשב 64 ביט (x64) עם Windows 10 בגרסה 1809 ומעלה, או Windows 11.

### מבנה התיקיות

- `MoodleHomework.py`: כל האפליקציה: ההתחברות ל-Moodle והסריקה, השרת המקומי, החלונות, העדכון האוטומטי והסנכרון לגיליון.
- `ui.html`, `widget.html`, `guide.html`: החלון הראשי, הווידג'ט לשולחן העבודה והמדריך שבתוך האפליקציה.
- `Code.gs`: הסקריפט של Google Apps Script לסנכרון לגיליון (רשות).
- `msix/`: המניפסט של חבילת החנות, הלוגואים שלה והסקריפט שממלא את המניפסט.
- `build_exe.bat`, `build_msix.bat`, `test_msix.bat`: סקריפטים לבנייה ולהתקנת ניסיון.
- `friend/`: מתקין לשיתוף גרסת הקובץ היחיד מחוץ לחנות.

### שלבי הבנייה

ב-Windows, כש-Python 3 מותקן:

1. **הרצה מקוד המקור:** `run_without_exe.bat`. הוא מתקין חבילות Python חסרות ופותח את האפליקציה.
2. **קובץ יחיד:** `build_exe.bat` יוצר את `MoodleHomework.exe` בעזרת PyInstaller.
3. **חבילה לחנות:** `build_msix.bat` בונה את האפליקציה, מריץ את הבדיקה העצמית שלה ויוצר את `MoodleHomework.msix`. נדרשים Python 3.9 ומעלה ו-Windows SDK.
4. **התקנת ניסיון:** `test_msix.bat` מתקין את החבילה שנבנתה במחשב הזה. נדרש מצב מפתחים. `test_msix.bat remove` מסיר אותה.

### תחזוקה ואחריות

**אני מתחזק את הפרויקט לפי ראות עיניי.** אין התחייבות לעדכונים, לתיקון תקלות, למענה לפניות או להמשך הפרויקט.

**הפרויקט ניתן כמות שהוא, והשימוש בו על אחריותך.** ככל שהחוק מתיר, אני לא אחראי לשום דבר שעלול לקרות בגללו או בקשר אליו, כולל נזק, אובדן מידע, מטלה שלא הופיעה, הגשה באיחור או ציון. את המטלות והמועדים צריך תמיד לבדוק באתר ה-Moodle עצמו.

### רישיון

- **שימוש אישי ללא רווח:** מותר להשתמש בקוד, לשנות אותו, לבנות עליו ולשתף אותו, לפי [הרישיון לשימוש אישי ולא מסחרי](LICENSE.md).
- **למטרות רווח או לתועלת ארגון כלשהו:** רק בהסכם נפרד בכתב איתי. כשיש הכנסות, ההסכם כולל אחוז מהן עבורי. הפרטים ב[שימוש מסחרי וארגוני](COMMERCIAL-USE.md).

הקוד גלוי, אבל זה לא "קוד פתוח" במובן המקובל. רכיבים של צד שלישי נשארים תחת הרישיונות שלהם. על ההתקנה מהחנות חלים תנאי החנות ותנאי השימוש שבקישור למעלה.

</div>
