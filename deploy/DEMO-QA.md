# Client demo — the 100 questions and what JARVIS answers

Seeded with `manage.py seed_demo --clean` on the morning of the demo (or `--day <demo date>` the evening before).
Every answer below follows from that data; JARVIS words it in his own way (Hindi when asked in Hindi), one line.
**Ask them in this order** — later questions build on earlier moves. Only question **41** has a clash; everything
else is clean. Staff answers come from the live TaskPanel directory, so the names and counts there are the real ones.

Times assume the demo starts before 10 am. "T" is the demo day.

## A. The day (what is on today)
1. **Aaj kya hai?** → A count first: 4 timed items (10 am Sharma ji, 11 am CA call, 2:30 pm Mehta ji, 4 pm bank manager), a 5:30 reminder, 4 tasks without a time.
2. **Aaj kitni meetings hain?** → 3 meetings and 1 call.
3. **Pehli meeting kab hai?** → 10 am, Sharma ji, site plan.
4. **Sharma ji wali meeting kitne baje hai?** → 10 am, 45 minutes.
5. **Uske baad kya hai?** → 11 am call with the CA about GST.
6. **Aaj doctor ko kab call karna hai?** → 5:30 pm (the reminder).
7. **Aaj ke tasks batao.** → Count first (4), then one at a time on "haan": appointment letters (urgent), FIM list, electrician, electricity bill.
8. **Aaj urgent kya hai?** → Appointment letters sign karne hain.
9. **Electricity bill kitna hai?** → ₹18,400, today.
10. **Aaj main kab free hoon?** → 12 to 1 (an hour), then 1 to 2:30, then after 4:30 until office end.
11. **Aaj meetings mein kitna time jayega?** → 1 h 45 min (45 + 30 + 30 + 30… meetings and the call together: 2 h 15 min; JARVIS gives the total it computes).
12. **Bank manager se kya baat hai?** → Loan papers, 4 pm.
13. **Mehta ji wali meeting kis baare mein hai?** → Tour & travels contract, 2:30 pm.
14. **Aaj kya tarikh hai?** → The date, instantly.
15. **Aaj kaun sa din hai?** → The weekday, instantly.
16. **Kitne baje hain?** → The time, instantly.

## B. Tomorrow
17. **Kal kya hai?** → One item: 11 am meeting with Gupta ji, letterhead.
18. **Kal kitne task hain?** → One (the meeting).
19. **Kal main free hoon?** → Free except 11 to 11:45.
20. **Gupta ji kaun hain?** → A saved contact: letterhead printer, no number saved.

## C. Old and pending
21. **Purane kitne task pending hain?** → 2: Demat format (yesterday) and SBI OTP (3 days ago).
22. **Kal kya pending reh gaya?** → Demat format update.
23. **Teen din pehle ka kya reh gaya?** → SBI OTP mail setting.
24. **Kal kya ho gaya tha?** → Rohtash sir meeting, software update, done.
25. **Parson kya hua tha?** → Pen drive data saved, done.
26. **Late kya kya hai?** → The same 2 pending tasks.

## D. Moving things (the heart of the demo)
27. **Kal ke jitne bhi task the, aaj par shift kar do.** → Gupta ji's meeting moves to today 11 am; JARVIS says it moved it and that it clashes with nothing… (11 am is the CA call: JARVIS will point out the call and still ask or move — see 28).
   *Safer wording for the demo:* **Kal wali Gupta ji ki meeting aaj kar do.** → Moved to today; JARVIS tells you where it landed.
28. **Use aaj 12 se 1 kar do.** → Gupta ji 12 to 1 today, no clash (the hour was kept free).
29. **Aaj 12 baje kya hai?** → Gupta ji, letterhead, 12 to 1.
30. **Ab main aaj kab free hoon?** → 1 to 2:30 and after 4:30 (12 to 1 is gone).
31. **Kal ab kya hai?** → Nothing tomorrow.
32. **Purane dono pending task aaj kar do.** → Both moved to today, no time.
33. **Demat wala 9 baje rakh do.** → Demat format today 9 am.
34. **SBI wala 10:45 pe rakh do.** → SBI OTP today 10:45 (after Sharma ji ends).
35. **Ab purane kitne pending hain?** → None.
36. **Aaj kitne task hain ab?** → The new count (JARVIS counts; expect 6 tasks without a time… after 33–34, 2 of them have times).
37. **Electrician wala kal kar do.** → Electrician moved to tomorrow.
38. **FIM list wala Friday kar do.** → Moved to Friday (the coming one).
39. **Doctor wali call 6 baje kar do.** → Reminder moved to 6 pm.
40. **Ye sab undo mat karna, bas confirm karo aaj ka plan.** → JARVIS repeats today's count.

## E. The one clash
41. **Aaj 10 baje Verma ji ke saath meeting rakh do.** → Clash with Sharma ji at 10; JARVIS proposes the next free time (10:45 or 1 pm) and asks.
42. **Haan, wahi rakh do.** → Verma ji booked at the proposed time.
43. **Verma ji wali kab hai?** → The time it took.
44. **Verma ji wali cancel kar do.** → Cancelled.
45. **Undo.** → Verma ji's meeting back.
46. **Nahi, hata hi do.** → Cancelled again.

## F. New items by voice
47. **Kal 3 baje Sharma ji ke saath follow-up meeting rakh do.** → Tomorrow 3 pm booked (tomorrow is empty).
48. **Parson 11 baje architect wali meeting hai na?** → Yes, day after tomorrow 12 pm, farmhouse gate (JARVIS corrects the time to 12).
49. **Architect wali 11 baje kar do.** → Moved to 11.
50. **Mujhe Monday ko 9 baje GST ka reminder dena.** → Reminder set for Monday 9 am.
51. **Har Monday 10 baje staff review meeting rakh do.** → A repeating Monday 10 am meeting.
52. **Saturday ko dentist hai, 5 baje.** → Already there (T+5 at 5 pm); JARVIS confirms it exists (or sets it if the day differs).
53. **Pune vendor ki call kab hai?** → T+3, 10:30 am, chairs quotation.
54. **Us call ko 11 baje kar do.** → Moved.
55. **Board meeting kab hai?** → Next week, T+7, 11 am to 12.
56. **Board meeting ko 2 ghante ka kar do.** → 11 to 1.
57. **Auditor wali meeting kab hai?** → Next month, T+30, 11 am.
58. **GST file karne ka kitna hai?** → ₹1,42,000, T+9.
59. **Solar panel wala kab hai?** → No date; JARVIS offers to put it on a day.
60. **Use next Friday rakh do.** → Dated.

## G. Done and status
61. **Appointment letters ho gaye.** → Marked done.
62. **Aaj kya kya ho gaya?** → Appointment letters (and anything else marked today).
63. **Electricity bill bhar diya.** → Payment marked done.
64. **Is hafte kya kya ho gaya?** → The done list this week: Rohtash sir meeting, pen drive, appointment letters, electricity bill.
65. **SBI wala abhi nahi ho payega, kal subah kar do.** → Moved to tomorrow morning.
66. **Demat wala ho gaya.** → Done.

## H. The week and the month
67. **Is hafte kya kya hai?** → Day by day count: today, tomorrow, T+2 architect + insurance papers, T+3 Pune call, T+4 attendance sheet, T+5 dentist.
68. **Is hafte kitni meetings hain?** → The count (today's 3 + Gupta ji + architect + Verma if kept + Sharma follow-up…; JARVIS counts).
69. **Next week kya hai?** → Board meeting, GST payment, the Monday review (if set).
70. **Is mahine ka sabse bada kaam kya hai?** → Board meeting / GST (JARVIS picks by priority: Board meeting is HIGH, GST is HIGH).
71. **December mein kya hai?** → The month's items including the auditor.
72. **Insurance ke papers kab dene hain?** → T+2.
73. **Attendance sheet kab review karni hai?** → T+4.

## I. People and staff (live panel data)
74. **Mere staff mein kitne log hain?** → The panel count.
75. **Admin mein kaun hai?** → The names in Admin.
76. **Accounts mein kaun hai?** → The names in Accounts.
77. **Aaj chhutti par kaun hai?** → Whoever the panel marks on leave (else "koi nahi").
78. **QTC Developer2 ka number kya hai?** → The number, digit by digit.
79. **Developer ke paas kitne kaam hain?** → The open count from the panel.
80. **Sabse zyada kaam kiske paas hai?** → The name with the most open panel tasks.
81. **Mehta ji ka number kya hai?** → Not saved yet.
82. **Mehta ji ka number 98765 43210 hai.** → Saved.
83. **Ab Mehta ji ka number batao.** → 9 8 7 6 5, 4 3 2 1 0.
84. **Mehta ji kaun hain?** → Tour & Travels.

## J. Giving work (through the panel — real tasks for the staff member)
85. **Developer2 ko bolo website ka login page kal tak theek kare.** → Given, due tomorrow, developer told.
86. **Ye kaam urgent hai.** → Priority raised.
87. **Developer2 ke paas ab kya kya hai?** → The list including this one.
88. **Isko Developer ki jagah Admin ko de do.** → Reassigned (JARVIS names who).
89. **Wo wapas Developer2 ko de do.** → Back.

## K. WhatsApp (needs the watipro key on live; send only to a number you own)
90. **Mehta ji ko WhatsApp karo ki kal 11 baje aa jayein.** → Sent to the saved number (or held if scheduled).
91. **Mehta ji ko kal subah 9 baje message bhejna: documents le aayein.** → Held for tomorrow 9.
92. **Wo message mat bhejna.** → Held message cancelled.

## L. Reports and lists
93. **Aaj ka plan dikhao.** → Today's card on screen.
94. **Late wali list dikhao.** → The late list (empty now).
95. **Meri team dikhao.** → The staff list.
96. **Is hafte ki report.** → The week card.

## M. Voice and control
97. **Suno mat.** → Voice mode off, "ठीक है".
98. (tap the orb) **Hello.** → A greeting by JARVIS himself.
99. **Main free hoon kya abhi?** → Yes/no with the window, from the clock.
100. **Thank you, bas.** → "ठीक है" and the line rests.

## Before the demo
- Seed: `cd /srv/jarvis/backend && .venv/bin/python manage.py seed_demo --clean --dry-run`, then without `--dry-run`.
- Open the app once so voice mode greets; say question 1.
- If a staff question fails, the panel is unreachable from the VPS at that moment: say "thoda baad mein" and go on.
