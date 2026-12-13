"""The task-management lanes (8 Dec 2026, his go: "task management is not a big thing; what I say or ask must be fast").

Everything he says to run his day is a closed set of shapes: put a meeting, move it, cancel it, mark it done, make it
longer or urgent, give work, remind, send a message, ask who with / when / what about, what is today, what is pending,
undo, show a list. Each shape is read here by pattern in a millisecond and done through the brain's OWN tools
(core/act.py: the same guard rails, versions, clash checks, undo) with a templated line — no model. The model reads
only a sentence no lane takes.

Entry: try_lanes(user, said) runs, in order, the clock and the lookups (core/quick.py), the orders (core/orders.py:
work for people, a reminder, a meeting, a WhatsApp, a contact) and the shapes here:

    done        "Appointment letters ho gaye", "Demat wala ho gaya", "Electricity bill bhar diya", "isko done kar do"
    cancel      "Verma ji wali cancel kar do", "usko hata do", "Sharma ji wali meeting delete kar do"
    move        "Demat wala 9 baje rakh do", "Electrician wala kal kar do", "FIM list wala Friday kar do",
                "use aaj 12 se 1 kar do", "isko 6 baje kar do", "Doctor wali call 6 baje kar do"
    longer      "Board meeting ko 2 ghante ka kar do"
    urgent      "ye kaam urgent hai", "isko urgent kar do"
    undo        "undo", "wapas karo"
    about       "kiske saath rakhi hai ye meeting", "Verma ji wali kab hai", "Sharma ji wali meeting kitne baje hai",
                "Mehta ji wali meeting kis baare mein hai"
    pending     "purane kitne task pending hain", "late kya kya hai", "kya pending hai"
    show        "aaj ka plan dikhao", "late wali list dikhao", "meri team dikhao", "is hafte ki report"

The item meant is the one in focus ("isko", "ye meeting", "jo abhi rakhi") from the brain's own references
(BrainRefs, the same "isko" the model reads), or the one open item whose title carries the words said ("Demat wala",
"Verma ji wali"); two matches become the brain's own which-one question (a PendingAsk, answered next turn), none
leaves the sentence to the model. A clash on a move becomes the brain's own clash question with its plan, so "haan"
next turn runs it exactly as it would for the model. Every lane records its exchange in the day's thread and sets the
focus, so the next sentence's "isko" means it, for the lanes and the model alike.
"""
import logging
import re
from datetime import date, time as dtime, timedelta

from . import dayresolve, orders, quick, services
from . import timeutils as tu
from .models import BrainRefs, Contact, Kind, PendingAsk, Priority, PrivateTask, Status

log = logging.getLogger("jarvis.lanes")

MAX_WORDS = 16
LISTED = 5

# ---------------------------------------------------------------------------------------------------- the words
_PRONOUN = re.compile(r"^(?:isko|ise|isi|iska|iski|iske|is|usko|use|usi|uska|uski|uske|us|ye|yeh|wo|woh|this|that|it|"
                      r"इसको|इसे|इसी|इसका|इसकी|इसके|इस|उसको|उसे|उसी|उसका|उसकी|उसके|उस|ये|यह|वो|वह)"
                      r"(?:\s+(?:wali|wala|wale|meeting|call|task|kaam|reminder|payment|वाली|वाला|वाले|मीटिंग|कॉल|टास्क|काम))*$", re.IGNORECASE)
_FOCUS_WORDS = re.compile(r"\b(?:abhi|just|last|pichhl[aie]|pichl[aie]|jo tumne|jo aapne|wali jo|ye wali|yeh wali|is wali|wo wali)\b|अभी|पिछल[ीा]|जो तुमने|जो आपने",
                          re.IGNORECASE)
_TARGET_TAIL = re.compile(r"(?:\s+(?:wali|wala|wale|वाली|वाला|वाले))?(?:\s+(?:meeting|call|task|kaam|reminder|payment|मीटिंग|कॉल|टास्क|काम))?"
                          r"(?:\s+(?:ko|ki|ka|को|की|का))?$", re.IGNORECASE)
_KIND_WORD = re.compile(r"\b(?:meeting|मीटिंग)\b|\b(?:call|कॉल)\b|\b(?:task|kaam|काम|टास्क)\b", re.IGNORECASE)

_DONE = re.compile(r"^(?P<target>.+?)\s+(?:ho ?gay[aie]|ho ?gy[aie]|kar diy[aie]|kar di|bhar diy[aie]|de diy[aie]|bhej diy[aie]|done|complete|"
                   r"completed|khatam|khatm|p[ou]+ra ho ?gay[aie]|nipat gay[aie]|finish|finished|हो ?गय[ाेी]|कर दिय[ाे]|कर दी|भर दिय[ाे]|पूरा हो ?गया|"
                   r"खत्म|done kar do|done karo|complete kar do|complete karo|डन कर दो)(?:\s+(?:hai|hain|h|है|हैं))?$", re.IGNORECASE)
_CANCEL = re.compile(r"^(?P<target>.+?)\s+(?:cancel kar do|cancel karo|cancel kar dena|cancel|hata do|hatao|hata dena|hata hi do|delete kar do|delete karo|"
                     r"delete|remove kar do|remove karo|remove|nikal do|nikaal do|kharij kar do|कैंसल कर दो|कैंसल करो|कैंसल|हटा दो|हटाओ|हटा ही दो|डिलीट कर दो|"
                     r"डिलीट करो|निकाल दो)$", re.IGNORECASE)
_MOVE_VERB = (r"(?:kar do|karo|kar dena|kardo|rakh do|rakho|rakh dena|rakhdo|shift kar do|shift karo|move kar do|move karo|daal do|dal do|"
              r"कर दो|करो|कर देना|रख दो|रखो|रख देना|शिफ्ट कर दो|मूव कर दो)")
_MOVE = re.compile(rf"^(?P<body>.+?)(?:\s+(?:pe|par|ko|पे|पर|को))?\s+(?P<verb>{_MOVE_VERB})$", re.IGNORECASE)
# "rakh do", "laga do", "fix karo", "set karo": a thing PLACED. With no reference to an item that exists (a pronoun, "wali",
# "wala", "… ko") that is a new item, never a move ("har Monday 10 baje staff review meeting rakh do").
_PLACE_VERB = re.compile(r"^(?:rakh|laga|fix|set|schedule|daal|dal|रख|लगा)", re.IGNORECASE)
_REFERENCE = re.compile(r"\b(?:wali|wala|wale)\b|वाली|वाला|वाले|(?:\s|^)(?:ko|को)$", re.IGNORECASE)
_REPEAT = re.compile(r"\b(?:har|every|roz|daily|weekly|monthly|hafte|mahine)\b|हर|रोज़|रोज|हफ्ते|महीने", re.IGNORECASE)
# A new thing described, not an item moved: "kal 3 baje Sharma ji ke saath follow-up meeting rakh do" is the model's (or
# the orders' meeting shape), never a move of the Sharma ji meeting that already exists.
_NEW_THING = re.compile(r"\b(?:ke saath|ke sath|ke sang|with|ka reminder|ki reminder|ka task|naya|nayi|new)\b|के साथ|के संग|नया|नई", re.IGNORECASE)
# Past tense and "given": questions the model reads with the thread ("Mansi ko kab diya tha").
_PAST_Q = re.compile(r"\b(?:diya|diye|di|bheja|bheji|bheje|assign|kiya|kiye|ki thi|tha|the|thi|hua|hui|hue)\b|दिया|दिये|भेजा|किया|था|थी|थे|हुआ|हुई|हुए", re.IGNORECASE)
_SPAN = re.compile(r"(?<!\d)(?P<a>\d{1,2})(?::(?P<am>\d{2}))?\s*(?:baje\s*)?(?:se|to|-|से)\s*(?P<b>\d{1,2})(?::(?P<bm>\d{2}))?\s*(?:baje|बजे)?(?!\d)", re.IGNORECASE)
_LONGER = re.compile(r"^(?P<target>.+?)\s+(?P<n>\d+|ek|do|teen|char|dedh|dhai|aadh[ae]|आधे|एक|दो|तीन|डेढ़|ढाई)\s*(?P<unit>ghante|ghanta|ghanton|hours?|hrs?|minute|minutes|min|mins|"
                     r"घंटे|घंटा|मिनट)\s*(?:ka|ki|की|का)\s+(?:kar do|karo|kar dena|rakh do|rakho|कर दो|करो|रख दो)$", re.IGNORECASE)
_URGENT = re.compile(r"^(?P<target>.+?)\s+(?:urgent|zaroori|zaruri|important|high priority|अर्जेंट|ज़रूरी|जरूरी)\s*(?:hai|h|है|kar do|karo|mark kar do|mark karo|कर दो|करो)$",
                     re.IGNORECASE)
_UNDO = re.compile(r"^(?:undo|undo kar do|undo karo|wapas karo|wapas kar do|wapas lo|wapas le lo|pehle jaisa kar do|revert|revert kar do|"
                   r"अनडू|वापस करो|वापस कर दो|वापस लो|पहले जैसा कर दो)$", re.IGNORECASE)
# The conversation is over: the fixed engine's own "end" (the phone rests the line), no model.
_END = re.compile(r"^(?:bas|bus|bas bas|thank you|thanks|thank u|thankyou|shukriya|dhanyavad|dhanyawad|bye|ok bye|okay bye|bye bye|"
                  r"theek hai bas|thik hai bas|bas thank you|thank you bas|thanks bas|chalo bas|bas itna hi|itna hi|"
                  r"बस|बस बस|थैंक यू|थैंक्स|शुक्रिया|धन्यवाद|बाय|ठीक है बस|बस इतना ही|इतना ही)[.!]*$", re.IGNORECASE)

_Q_WHEN = re.compile(r"\b(?:kab hai|kab ki hai|kab ko hai|kab|kitne baje hai|kitne baje ki hai|kitne baje|kis time hai|kis time|kis din hai|kis din|"
                     r"what time|when)\b|कब है|कब|कितने बजे|किस टाइम|किस दिन", re.IGNORECASE)
_Q_WITH = re.compile(r"\b(?:kiske saath|kis ke saath|kiske sath|kis ke sath|kiske sang|with whom|who with|kis se|kisse)\b|किसके साथ|किस से|किससे", re.IGNORECASE)
_Q_ABOUT = re.compile(r"\b(?:kis baare mein|kis baare me|kis bare mein|kis bare me|kis baare|kis bare|kya baat hai|kis liye hai|kis liye|about what|what about|"
                      r"kya hai)\b|किस बारे में|किस बारे|क्या बात है|किस लिए", re.IGNORECASE)
_Q_TAIL = re.compile(r"\b(?:rakhi hai|rakhi h|rakhi|rakha hai|rakha|hai|hain|h|thi|tha|ki hai|ka hai|ye|yeh|wo|woh|jo|tumne|aapne|abhi|just|now|is|it|that|this|the)\b"
                     r"|रखी है|रखी|रखा है|रखा|है|हैं|थी|था|ये|यह|वो|वह|जो|तुमने|आपने|अभी", re.IGNORECASE)

_PENDING = [
    re.compile(r"^(?:purane|puraane|old|pichhle|pichle|late|pending|baaki|baki|bache hue|bache|पुराने|पिछले|लेट|पेंडिंग|बाकी|बचे हुए)\s*(?:wale|wali|वाले|वाली)?\s*"
               r"(?:kitne|kitni|kitna|kya kya|kya|kaun se|konse|kaunse|कितने|कितनी|क्या क्या|क्या|कौन से)?\s*(?:task|tasks|kaam|cheezein|items?|टास्क|काम|चीज़ें)?\s*"
               r"(?:pending|late|baaki|baki|reh gaye|reh gaya|rah gaye|bache|बाकी|पेंडिंग|रह गए|रह गया|बचे)?\s*(?:hain|hai|h|हैं|है)?$", re.IGNORECASE),
    re.compile(r"^(?:kya|kya kya|kitne|kitna|kaun se|konse|क्या|क्या क्या|कितने|कौन से)\s*(?:task|tasks|kaam|टास्क|काम)?\s*(?:pending|late|baaki|baki|reh gaye|reh gaya|"
               r"पेंडिंग|लेट|बाकी|रह गए|रह गया)\s*(?:hain|hai|h|हैं|है)?$", re.IGNORECASE),
    re.compile(r"^(?:what(?:s| is)?|which|how many)\s*(?:tasks?|items?|things?)?\s*(?:are|is)?\s*(?:still)?\s*(?:pending|late|overdue|left)(?:\s+from (?:before|earlier))?$", re.IGNORECASE),
]
_SHOW = [
    (re.compile(r"^(?:aaj|आज|today)\s*(?:ka|ki|का|की|'?s)?\s*(?:plan|schedule|list|program|पूरा प्लान|प्लान|शेड्यूल|लिस्ट)\s*(?:dikhao|dikha do|dikhana|show|dikhaiye|दिखाओ|दिखा दो|दिखाइए)$", re.IGNORECASE), "today"),
    (re.compile(r"^(?:show|dikhao|दिखाओ)\s*(?:me\s*)?(?:today'?s|aaj ka|आज का)\s*(?:plan|schedule|list)$", re.IGNORECASE), "today"),
    (re.compile(r"^(?:late|पेंडिंग|pending|लेट|purane|पुराने)\s*(?:wali|wale|वाली|वाले)?\s*(?:list|लिस्ट|tasks?|items?|kaam)?\s*(?:dikhao|dikha do|dikhana|show|दिखाओ|दिखा दो)$", re.IGNORECASE), "late"),
    (re.compile(r"^(?:meri|mera|my|मेरी|मेरा)?\s*(?:team|staff|टीम|स्टाफ|स्टाफ़)\s*(?:list|लिस्ट)?\s*(?:dikhao|dikha do|dikhana|show|दिखाओ|दिखा दो)$", re.IGNORECASE), "people"),
    (re.compile(r"^(?:is|iss|this|इस)\s*(?:hafte|week|हफ्ते|हफ़्ते|सप्ताह)\s*(?:ki|ka|की|का)?\s*(?:report|plan|schedule|list|रिपोर्ट|प्लान)(?:\s*(?:dikhao|dikha do|show|दिखाओ|दिखा दो|batao))?$", re.IGNORECASE), "week"),
    (re.compile(r"^(?:week|weekly|hafte ki|हफ्ते की)\s*(?:report|रिपोर्ट)$", re.IGNORECASE), "week"),
    (re.compile(r"^(?:upcoming|aane wale|आने वाले)\s*(?:tasks?|kaam|काम|items?)?\s*(?:dikhao|dikha do|show|दिखाओ)$", re.IGNORECASE), "upcoming"),
]
_HOURS_WORD = {"ek": 1, "do": 2, "teen": 3, "char": 4, "dedh": 1.5, "dhai": 2.5, "aadha": 0.5, "aadhe": 0.5, "आधे": 0.5, "एक": 1, "दो": 2, "तीन": 3, "डेढ़": 1.5, "ढाई": 2.5}

# ---- the second set (9 Dec 2026): the week and the month, what got done, a time of day, the urgent ones, the first and
# the last, "uske baad", an amount, who someone is ----------------------------------------------------------------------
_SPAN_WORD = (r"(?P<span>(?:is|iss|this|इस)\s+(?:hafte|week|हफ्ते|हफ़्ते|सप्ताह)|(?:agle|agla|next|coming|aane wale|अगले|आने वाले)\s+(?:hafte|week|हफ्ते|हफ़्ते|सप्ताह)|"
             r"(?:is|iss|this|इस)\s+(?:mahine|month|महीने|माह)|(?:agle|agla|next|अगले)\s+(?:mahine|month|महीने|माह)|"
             r"(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|"
             r"जनवरी|फरवरी|फ़रवरी|मार्च|अप्रैल|मई|जून|जुलाई|अगस्त|सितंबर|अक्टूबर|नवंबर|दिसंबर)(?:\s+(?:mein|me|में))?)")
_SPAN_LIST = re.compile(rf"^{_SPAN_WORD}\s*{quick._SMALL}(?P<what>meetings?|मीटिंग|calls?|कॉल|tasks?|kaam|काम|plan|schedule|report|प्लान|रिपोर्ट|kya kya|kya|क्या क्या|क्या)?\s*"  # noqa: SLF001
                        r"(?:kya kya|kya|kaun se|konse|kitni|kitne|क्या क्या|क्या|कौन से|कितनी|कितने)?\s*(?:hai|hain|h|है|हैं)?$", re.IGNORECASE)
_SPAN_COUNT = re.compile(rf"^{_SPAN_WORD}\s*{quick._SMALL}(?:kitni|kitne|कितनी|कितने)\s*(?P<what>meetings?|मीटिंग|calls?|कॉल|tasks?|kaam|काम)\s*(?:hai|hain|h|है|हैं)?$", re.IGNORECASE)  # noqa: SLF001
_BIGGEST = re.compile(rf"^{_SPAN_WORD}\s*{quick._SMALL}(?:sabse|सबसे)\s*(?:bada|badi|important|zaroori|zaruri|बड़ा|बड़ी|ज़रूरी)\s*(?:kaam|task|cheez|काम|चीज़)?\s*(?:kya|kaun sa|konsa|क्या|कौन सा)?\s*(?:hai|है)?$", re.IGNORECASE)  # noqa: SLF001
_DONE_LIST = re.compile(r"^(?P<day>.*?)\s*(?:kya kya|kya|kaun se|konse|kitne|kitna|what|क्या क्या|क्या|कौन से|कितने)?\s*(?:kaam|tasks?|काम)?\s*"
                        r"(?:ho gay[aei]|ho gy[aei]|hua|hue|hui|complete hu[aei]|done hu[aei]|khatam hu[aei]|nipt[ae]|got done|was done|were done|"
                        r"हो गय[ाेी]|हुआ|हुए|हुई|पूरा हुआ|पूरे हुए|निपट[ाे])\s*(?:tha|the|thi|hai|hain|h|था|थे|थी|है|हैं)?$", re.IGNORECASE)
_AT_TIME = re.compile(rf"^(?:{quick._DAYWORD})?\s*(?:ki|ka|ke|की|का|के)?\s*(?P<time>(?:subah|dopahar|shaam|sham|raat|सुबह|दोपहर|शाम|रात)?\s*\d{{1,2}}(?::\d{{2}})?\s*(?:baje|bje|am|pm|बजे)|"  # noqa: SLF001
                      r"(?:saadhe|sadhe|dedh|dhai|paune|sawa)\s*\d{1,2}(?:\s*(?:baje|bje))?)\s*"
                      r"(?:ko|pe|par|को|पे|पर)?\s*(?:kya|kaun si|konsi|kiske saath|kiske sath|kis ke saath|with whom|who|what|क्या|कौन सी|किसके साथ)\s*"
                      r"(?:meeting|call|मीटिंग|कॉल)?\s*(?:hai|hain|h|है|हैं)?$", re.IGNORECASE)
_URGENT_Q = re.compile(r"^(?P<day>aaj|kal|today|tomorrow|आज|कल)?\s*(?:ka|ki|ke|का|की|के)?\s*(?:kya|kya kya|kaun sa|konsa|क्या|क्या क्या|कौन सा)?\s*(?:urgent|zaroori|zaruri|important|अर्जेंट|ज़रूरी|जरूरी)\s*"
                       r"(?:kaam|task|kya|kya kya|काम|टास्क|क्या|क्या क्या)?\s*(?:hai|hain|h|है|हैं)?$", re.IGNORECASE)
_FIRST_LAST = re.compile(rf"^(?:{quick._DAYWORD})?\s*(?:ki|ka|ke|की|का|के|meri|मेरी)?\s*(?P<which>pehli|pehla|first|aakhri|akhri|last|आखिरी|पहली|पहला)\s*"  # noqa: SLF001
                         r"(?P<what>meeting|call|kaam|task|cheez|मीटिंग|कॉल|काम)?\s*(?:kab|kitne baje|kya|kaun si|konsi|kiske saath|kiske sath|kis ke saath|with whom|"
                         r"कब|कितने बजे|क्या|कौन सी|किसके साथ)?\s*(?:hai|hain|h|है|हैं)?$", re.IGNORECASE)
_AFTER = re.compile(r"^(?:uske|iske|us ke|is ke|phir|fir|उसके|इसके|फिर)\s*(?:baad|bad|बाद)?\s*(?:kya|kaun si|konsi|क्या|कौन सी)?\s*(?:hai|hain|है|हैं)?$", re.IGNORECASE)
_AMOUNT = re.compile(r"^(?P<target>.+?)\s+(?:ka|ki|ke|का|की|के)?\s*(?:kitna|kitne ka|kitne ki|amount|kitna amount|कितना|कितने का|कितने की)\s*(?:hai|h|है|rupaye|रुपये|rs)?$", re.IGNORECASE)
_WHO = re.compile(r"^(?P<name>[A-Za-zऀ-ॿ][A-Za-zऀ-ॿ.'-]*(?:\s+[A-Za-zऀ-ॿ][A-Za-zऀ-ॿ.'-]*){0,2})\s+(?:kaun|kon|who)\s*(?:hain|hai|h|हैं|है|is|are)?$", re.IGNORECASE)
_NOT_WHO = {"aaj", "kal", "ye", "yeh", "wo", "woh", "mera", "meri", "mere", "staff", "team", "sabse", "pehli", "agli", "next", "admin", "accounts",
            "chhutti", "chutti", "leave", "free", "busy", "late", "pending", "आज", "कल", "ये", "वो", "मेरा", "मेरी", "मेरे", "टीम", "छुट्टी"}
_MONTHS = {"january": 1, "jan": 1, "जनवरी": 1, "february": 2, "feb": 2, "फरवरी": 2, "फ़रवरी": 2, "march": 3, "mar": 3, "मार्च": 3, "april": 4, "apr": 4, "अप्रैल": 4,
           "may": 5, "मई": 5, "june": 6, "jun": 6, "जून": 6, "july": 7, "jul": 7, "जुलाई": 7, "august": 8, "aug": 8, "अगस्त": 8, "september": 9, "sep": 9, "sept": 9,
           "सितंबर": 9, "october": 10, "oct": 10, "अक्टूबर": 10, "november": 11, "nov": 11, "नवंबर": 11, "december": 12, "dec": 12, "दिसंबर": 12}
_HI_DAY_SHORT = ["सोम", "मंगल", "बुध", "गुरु", "शुक्र", "शनि", "रवि"]
# What may stand before "kya kya ho gaya" for it to be a question about a day's finished work: day words only ("kal wala
# kaam ho gaya" names an item, and is the done lane's).
_DAY_ONLY = re.compile(r"^(?:(?:aaj|kal|parso|parson|narso|today|yesterday|tomorrow|beete hue kal|beete kal|pichhle|pichle|is|iss|this|hafte|week|mahine|month|"
                       r"ka|ki|ke|mein|me|teen|do|char|\d|din|pehle|आज|कल|परसों|बीते हुए कल|पिछले|इस|हफ्ते|हफ़्ते|सप्ताह|महीने|का|की|के|में|तीन|दो|दिन|पहले)\s*)*$", re.IGNORECASE)
# Verb endings and small words around an item's name that are not in its title ("GST file karne ka kitna hai").
_NOT_IN_TITLE = re.compile(r"\b(?:karne|karna|karni|karo|kar|dena|dene|deni|lena|lene|leni|hona|hone|honi|wala|wali|wale|ji|sahab|sir|ka|ki|ke|ko)\b|"
                           r"करने|करना|करनी|देना|देने|लेना|लेने|वाला|वाली|वाले|जी|का|की|के|को", re.IGNORECASE)


# ---------------------------------------------------------------------------------------------------- the entry
def try_lanes(user, said: str, include_private: bool = True) -> dict | None:
    """The draft for a sentence a lane answers, or None (the model reads it then). Nothing written when None."""
    try:
        draft = offer_answer(user, said, include_private)  # "haan" to an offer JARVIS just made is that answer first
        if draft is not None:
            return draft
    except Exception:  # noqa: BLE001
        log.exception("offer answer failed for %r", said[:80])
    draft = quick.answer(user, said, include_private)
    if draft is None:
        draft = orders.try_order(user, said, include_private)
    if draft is None:
        draft = try_task(user, said, include_private)
    if draft is None:
        log.info("lanes: none for %r (the model reads it)", " ".join((said or "").split())[:120])  # the exact words, for the next lane
    return draft


def control(user, said: str, include_private: bool = True) -> dict | None:
    """The only sentences answered before the reader reads them (11 Dec 2026, his rule: "you have to understand the
    intent"): words that cannot mean two things — the clock asked for, "undo", "bas / thank you", and "haan / nahi"
    to a clash question JARVIS has open (or to an offer it just made). Everything else is understood first (core/reader.py)."""
    try:
        got = offer_answer(user, said, include_private)
        if got is not None:
            return got
    except Exception:  # noqa: BLE001
        log.exception("offer answer failed for %r", said[:80])
    try:
        got = _clash_answer(user, said, include_private)
        if got is not None:
            return got
    except Exception:  # noqa: BLE001
        log.exception("clash answer failed for %r", said[:80])
    kind = quick.kind_of(said)
    if kind:
        en, hi = quick.lines_for(kind)
        return quick._draft(user, said, en, hi)  # noqa: SLF001
    s = orders._plain(said)  # noqa: SLF001
    if not s or len(s.split()) > 6:
        return None
    try:
        if _END.match(" ".join(re.sub(r"[,.!।]", " ", s).split())):
            return _end(user, said, include_private)
        if _UNDO.match(s):
            return _run(user, said, include_private, "undo", lambda t, act: act._undo(t, {}))  # noqa: SLF001
    except Exception:  # noqa: BLE001
        log.exception("control lane failed for %r", said[:80])
    return None


def try_task(user, said: str, include_private: bool = True) -> dict | None:
    """The shapes of this module; None when the sentence is not one of them or the item meant is not clear."""
    try:
        # Before the leading words are stripped: "haan", "theek hai", "ji" ARE the answer here.
        got = _clash_answer(user, said, include_private)
        if got is not None:
            return got
    except Exception:  # noqa: BLE001 — a lane that breaks is a lane that steps aside
        log.exception("clash answer lane failed for %r", said[:80])
    s = orders._plain(said)  # noqa: SLF001 — the same leading and trailing words stripped
    if not s or len(s.split()) > MAX_WORDS:
        return None
    try:
        if _END.match(" ".join(re.sub(r"[,.!।]", " ", s).split())):  # "Thank you, bas."
            return _end(user, said, include_private)
        if _UNDO.match(s):
            return _run(user, said, include_private, "undo", lambda t, act: act._undo(t, {}))  # noqa: SLF001
        for pattern, kind in _SHOW:
            if pattern.match(s):
                return _show(user, said, include_private, kind)
        if any(p.match(s) for p in _PENDING):
            return _pending(user, said, include_private)
        m = _SPAN_COUNT.match(s)
        if m:
            return _span(user, said, include_private, m.group("span"), m.group("what") or "", count_only=True)
        m = _BIGGEST.match(s)
        if m:
            return _biggest(user, said, include_private, m.group("span"))
        m = _SPAN_LIST.match(s)
        if m:
            return _span(user, said, include_private, m.group("span"), m.group("what") or "")
        m = _DONE_LIST.match(s)
        if m and _DAY_ONLY.match(m.group("day") or ""):
            got = _done_list(user, said, include_private, m.group("day") or "aaj", s)
            if got is not None:
                return got
        m = _AT_TIME.match(s)
        if m:
            return _at_time(user, said, include_private, m.group("day") or "aaj", m.group("time"))
        m = _URGENT_Q.match(s)
        if m:
            return _urgent_list(user, said, include_private, m.group("day") or "aaj")
        m = _FIRST_LAST.match(s)
        if m:
            return _first_last(user, said, include_private, m.group("day") or "aaj", m.group("which").lower(), (m.group("what") or "").lower())
        if _AFTER.match(s):
            return _after(user, said, include_private)
        m = _AMOUNT.match(s)
        if m:
            got = _amount(user, said, include_private, m.group("target"))
            if got is not None:
                return got
        m = _WHO.match(s)
        if m and not any(w.lower() in _NOT_WHO for w in m.group("name").split()):
            got = _who(user, said, include_private, m.group("name"))
            if got is not None:
                return got
        m = _LONGER.match(s)
        if m:
            return _longer(user, said, include_private, m)
        m = _URGENT.match(s)
        if m:
            return _urgent(user, said, include_private, m.group("target"))
        m = _DONE.match(s)
        if m:
            return _done(user, said, include_private, m.group("target"))
        m = _CANCEL.match(s)
        if m:
            return _cancel(user, said, include_private, m.group("target"))
        m = _MOVE.match(s)
        if m and not _NEW_THING.search(s) and not _REPEAT.search(s):
            return _move(user, said, include_private, m.group("body"), m.group("verb"))
        if len(s.split()) <= 12 and not _PAST_Q.search(s):
            return _about(user, said, include_private, s)
        return None
    except Exception:  # noqa: BLE001 — a lane that breaks is a lane that steps aside; the model reads the sentence
        log.exception("task lane failed for %r", said[:80])
        return None


# ---------------------------------------------------------------------------------------------------- the item meant
def _focus(user) -> dict | None:
    state = BrainRefs.objects.filter(user=user).first()
    return state.focus if state and isinstance(state.focus, dict) and state.focus.get("id") else None


def _open_items(t) -> list[dict]:
    dash = t.facts.dash
    return [i for key in ("overdue", "today", "upcoming", "anytime") for i in (dash.get(key) or []) if t.facts.keep(i)]


def _target(t, text: str) -> tuple[dict | None, list[dict], str]:
    """(the one item meant, the candidates when several, the words that named it): a pronoun means the item in focus;
    words mean the open item whose title carries them. (None, [], words) when nothing fits."""
    words = " ".join((text or "").split())
    words = _TARGET_TAIL.sub("", words).strip() or words
    if not words:
        return None, [], ""
    if _PRONOUN.match(words) or _FOCUS_WORDS.search(words):
        f = _focus(t.user)
        item = t.item(f["id"]) if f else None
        return (_seen(t, item), [], words) if item else (None, [], words)
    low = words.lower()
    kind = Kind.MEETING if re.search(r"\b(?:meeting|मीटिंग)\b", low) else Kind.CALL if re.search(r"\b(?:call|कॉल)\b", low) else ""
    bare = _KIND_WORD.sub(" ", words)
    bare = _NOT_IN_TITLE.sub(" ", bare)
    bare = " ".join(bare.split())
    if not bare:
        return None, [], words
    from . import assistant  # noqa: PLC0415 — assistant builds on this module's neighbours
    matches = assistant._match_items(bare, _open_items(t))  # noqa: SLF001 — the engine's own matcher, by the title's words
    if kind:
        narrowed = [m for m in matches if m.get("kind") == kind]
        matches = narrowed or matches
    # Every real word said (four letters or more) must be in the title: "QTC Developer2 ka number" is not the "Q4 numbers"
    # meeting, "staff review meeting" is not the attendance-sheet task. A lane never acts on the wrong item; with no real
    # word at all ("aaj 12 baje") there is nothing to match.
    strong = [w for w in re.findall(r"[a-z0-9ऀ-ॿ]+", bare.lower()) if len(w) >= 4]
    if not strong:
        return None, [], words
    matches = [m for m in matches if all(w in str(m.get("title") or "").lower() for w in strong)]
    if len(matches) == 1:
        item = t.item(matches[0]["id"])
        return (_seen(t, item), [], words) if item else (None, [], words)
    return None, matches[:5], words


def _seen(t, item: dict) -> dict:
    """The lane found the item in the database this very moment: the brain's tools take it as seen at this version
    (they refuse an item the thread has not seen, so the model never acts on an old picture)."""
    if item.get("version") is not None:
        t.shown[str(item["id"])] = int(item["version"])
    return item


def _title(item: dict) -> str:
    return str(item.get("title") or "")[:80]


# ---------------------------------------------------------------------------------------------------- doing and saying
def _turn(user, said: str, include_private: bool):
    """A turn of the brain's own kind, as act._run opens one: the references row and the open question loaded, so the
    lane's bookkeeping (the focus, a clash's plan, a question closed by a change) is the brain's bookkeeping."""
    from . import act  # noqa: PLC0415 — act builds on this module's neighbours
    t = act._Turn(user, " ".join(said.split()), include_private, None, None, "")  # noqa: SLF001
    t.state = BrainRefs.objects.filter(user=user).first()
    act._load_ask(t)  # noqa: SLF001
    return act, t


def _finish(act, t, user, said: str, en: str, hi: str, name: str, about: list | None = None, ask: dict | None = None, show: str = "") -> dict:
    """The lane's draft, with the brain's own bookkeeping: the thread, the focus, an open question's plan, the state."""
    data: dict = {"say_en": en, "say_hi": hi, "about": [str(x) for x in (about or [])], "show": show, "show_params": {}, "learned": ""}
    if ask:
        data["ask"] = ask
    try:
        act._settle_asks(t, data)  # noqa: SLF001 — a clash or a which-one this turn ended on becomes the open question
        act._save_state(t, data)   # noqa: SLF001 — the focus: what was changed or spoken about
    except Exception:  # noqa: BLE001 — the change stands even when the bookkeeping fails
        log.exception("task lane %s: the state could not be saved", name)
    draft = act._finish(t, data, "lane")  # noqa: SLF001
    draft["engine"] = "lane"
    draft["lane"] = name  # which lane (core/suggest.py adds no offer after an answer to a question, or an undo)
    try:
        from . import evidence  # noqa: PLC0415
        act.record_exchange(user, said, en, hi)
        if t.writes:
            act.forget_answers(user)
            evidence.forget(user)
    except Exception:  # noqa: BLE001
        log.exception("task lane %s could not be recorded", name)
    log.info("task lane %s: %r -> %r", name, said[:80], (hi or en)[:100])
    return draft


def _run(user, said: str, include_private: bool, name: str, do) -> dict | None:
    """A tool of the brain run for the lane; its own line when it gave one."""
    act, t = _turn(user, said, include_private)
    facts = do(t, act)
    if not isinstance(facts, dict) or facts.get("done") is not True:
        log.info("task lane %s stepped aside: %s", name, (facts or {}).get("error") if isinstance(facts, dict) else "no facts")
        return None
    en, hi = str(facts.get("said") or "").strip(), str(facts.get("said_hi") or "").strip()
    if not (en or hi):
        en, hi = "Done.", "हो गया।"
    return _finish(act, t, user, said, en, hi, name)


def _which_one(user, said: str, include_private: bool, words: str, tool: str, args: dict) -> dict | None:
    """Two or more items fit the words: the fixed engine's own which-one question (its candidates ride on the phone, and
    the next answer — "dono", "pehli", "Monday wali" — is read by the engine itself, no model). None when the engine
    found nothing to ask about either: the model reads the sentence."""
    from . import assistant, livevoice  # noqa: PLC0415 — both build on this module's neighbours
    form_name = {"cancel_items": "cancel_item", "complete_item": "complete", "move_item": "change", "edit_item": "change"}[tool]
    form: dict = {"which_words": words, "said": said}
    if tool == "move_item":
        form.update({"due_date": args.get("date") or "", "due_time": args.get("time") or "", "duration_minutes": args.get("minutes") or 0})
    elif tool == "edit_item":
        form.update({"duration_minutes": args.get("minutes") or 0, "priority": args.get("priority") or ""})
    cmd = livevoice.cmd_for(user, form_name, form)
    cmd.pop("_said", None)
    draft = assistant.build_draft(user, said, include_private=include_private, cmd=cmd, lanes=False)
    if not (draft.get("needs_clarification") or draft.get("booked")):
        return None
    log.info("task lane %s: the engine asks which one for %r", tool, said[:80])
    return draft


def _done(user, said: str, include_private: bool, target_text: str) -> dict | None:
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, target_text)
    if several:
        return _which_one(user, said, include_private, words, "complete_item", {})
    if item is None:
        return None
    facts = act._complete_item(t, {"id": item["id"]})  # noqa: SLF001
    if facts.get("done") is not True:
        log.info("task lane done stepped aside: %s", facts.get("error") or facts.get("asked") or facts)
        return None
    title = _title(item)
    return _finish(act, t, user, said, f"Done: {title}.", f"हो गया: {title}।", "done", about=[item["id"]])


def _cancel(user, said: str, include_private: bool, target_text: str) -> dict | None:
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, target_text)
    if several:
        return _which_one(user, said, include_private, words, "cancel_items", {})
    if item is None:
        return None
    facts = act._cancel_items(t, {"ids": [item["id"]]})  # noqa: SLF001
    if not facts.get("cancelled"):
        log.info("task lane cancel stepped aside: %s", facts.get("error") or facts.get("note") or facts)
        return None
    title = _title(item)
    return _finish(act, t, user, said, f"Cancelled: {title}. Say undo to bring it back.", f"{title} हटा दिया। वापस लाने के लिए undo बोलिए।", "cancel", about=[item["id"]])


def _span_of(mid: str) -> tuple[str, int] | None:
    """"12 se 1", "2 se 3:30": (HH:MM, minutes) read the office way (an hour under 8 is the afternoon)."""
    m = _SPAN.search(mid or "")
    if not m:
        return None
    a, b = int(m.group("a")), int(m.group("b"))
    am, bm = int(m.group("am") or 0), int(m.group("bm") or 0)
    if not (0 <= a <= 23 and 0 <= b <= 23 and am < 60 and bm < 60):
        return None
    if a < 8:
        a += 12
    if b < 8 or b < a % 12:
        b += 12
    if b <= a:
        b += 12 if b + 12 <= 23 else 0
    minutes = (b * 60 + bm) - (a * 60 + am)
    if minutes <= 0 or minutes > 12 * 60:
        return None
    return f"{a:02d}:{am:02d}", minutes


def _move(user, said: str, include_private: bool, body: str, verb: str) -> dict | None:
    """"Demat wala 9 baje rakh do", "use aaj 12 se 1 kar do", "Electrician wala kal kar do": the time words of the body
    are the new moment, the rest of it names the item."""
    span = _span_of(body)
    when_words, target_text = orders.split_when(_SPAN.sub(" ", body) if span else body)
    if not target_text.strip():
        return None
    # The body as said, with the time words out: the reference ("… ko", "wali") is read there, before the edges are trimmed.
    said_target = orders._WHEN_PHRASE.sub(" ", _SPAN.sub(" ", body) if span else body).strip()  # noqa: SLF001
    referenced = bool(_PRONOUN.match(target_text.strip()) or _REFERENCE.search(said_target) or _FOCUS_WORDS.search(said_target))
    if _PLACE_VERB.match(verb) and not referenced:
        return None  # a thing placed, nothing pointed at: a new item, for the orders or the model
    return _move_item(user, said, include_private, target_text, when_words, span)


def move_to(user, said: str, include_private: bool, target_text: str, when_words: str) -> dict | None:
    """An item moved by the reader's reading (the words naming it, the new time as said); None when the item or the
    time is not clear (the brain reads it then, nothing changed)."""
    span = _span_of(when_words)
    if span:
        when_words = " ".join(_SPAN.sub(" ", when_words).split())
    if not (target_text or "").strip():
        return None
    return _move_item(user, said, include_private, target_text, when_words, span)


def _move_item(user, said: str, include_private: bool, target_text: str, when_words: str, span) -> dict | None:
    from . import livevoice  # noqa: PLC0415 — livevoice imports this module's neighbours

    read = livevoice.when_from_words(when_words) if when_words else {"due_date": "", "due_time": ""}
    d, tm = read["due_date"], read["due_time"]
    minutes = 0
    if span:
        tm, minutes = span
    if not (d or tm):
        return None
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, target_text)
    args = {k: v for k, v in (("date", d), ("time", tm), ("minutes", minutes)) if v}
    if several:
        return _which_one(user, said, include_private, words, "move_item", args)
    if item is None:
        return None
    if tm and not d:
        # A time alone on an item whose day is gone, or that has none: today ("Demat wala 9 baje rakh do" on a late task
        # must not land on yesterday 9 AM).
        b = t.facts.brief(item)
        on = (b.get("start") or "")[:10] or str(item.get("due_date") or "")
        if not on or on < t.facts.today.isoformat():
            args["date"] = t.facts.today.isoformat()
    facts = act._move_item(t, {"id": item["id"], **args})  # noqa: SLF001
    title = _title(item)
    if facts.get("clash"):
        return _clash_question(act, t, user, said, title, facts, "move")
    if facts.get("done") is not True:
        log.info("task lane move stepped aside: %s", facts.get("error") or facts.get("asked") or facts.get("changed") or facts)
        return None
    if minutes:
        edited = act._edit_item(t, {"id": item["id"], "minutes": minutes})  # noqa: SLF001 — "12 se 1": the length too
        if edited.get("done") is not True:
            log.info("task lane move: the length could not be set (%s)", edited.get("error"))
    when, when_hi = facts.get("when") or "", facts.get("when_hi") or ""
    return _finish(act, t, user, said, f"Done: {title}, {when}.", f"हो गया: {title}, {when_hi}।", "move", about=[item["id"]])


def _clash_question(act, t, user, said: str, title: str, facts: dict, name: str) -> dict:
    """A move or a new meeting ran into another: the brain's own clash question, its plan kept for next turn's "haan"."""
    address, address_hi = services.address_of(user), services.address_hi_of(user)
    blocker = (facts.get("clash") or [{}])[0]
    other, from_, to = str(blocker.get("title") or "another meeting"), str(blocker.get("from") or ""), str(blocker.get("to") or "")
    sug = facts.get("suggested") or {}
    if sug:
        en = f"{address}, {other} is {from_} to {to}. {title} at {sug.get('when') or ''} instead?"
        hi = f"{address_hi}, {from_} से {to} {other} है। {title} {sug.get('when_hi') or ''} रख दूँ?"
    else:
        en = f"{address}, {other} is {from_} to {to}; nothing else is free that day. Keep it there anyway?"
        hi = f"{address_hi}, {from_} से {to} {other} है, और उस दिन जगह नहीं है। फिर भी वहीं रखूँ?"
    return _finish(act, t, user, said, en, hi, name)


def _longer(user, said: str, include_private: bool, m) -> dict | None:
    n_raw, unit = m.group("n").lower(), m.group("unit").lower()
    n = _HOURS_WORD.get(n_raw)
    if n is None:
        try:
            n = float(n_raw)
        except ValueError:
            return None
    minutes = int(n * 60) if unit.startswith(("gh", "hour", "hr", "घं")) else int(n)
    if not 0 < minutes <= 1440:
        return None
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, m.group("target"))
    if several:
        return _which_one(user, said, include_private, words, "edit_item", {"minutes": minutes})
    if item is None:
        return None
    facts = act._edit_item(t, {"id": item["id"], "minutes": minutes})  # noqa: SLF001
    if facts.get("done") is not True:
        return None
    title = _title(item)
    h, mm = divmod(minutes, 60)
    length_en = f"{h} h {mm} min" if h and mm else f"{h} h" if h else f"{mm} min"
    length_hi = f"{h} घंटे {mm} मिनट" if h and mm else f"{h} घंटे" if h else f"{mm} मिनट"
    return _finish(act, t, user, said, f"Done: {title}, {length_en}.", f"हो गया: {title}, {length_hi}।", "longer", about=[item["id"]])


def _urgent(user, said: str, include_private: bool, target_text: str) -> dict | None:
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, target_text)
    if several:
        return _which_one(user, said, include_private, words, "edit_item", {"priority": Priority.URGENT})
    if item is None:
        return None
    facts = act._edit_item(t, {"id": item["id"], "priority": Priority.URGENT})  # noqa: SLF001
    if facts.get("done") is not True:
        return None
    title = _title(item)
    return _finish(act, t, user, said, f"Done: {title} is urgent now.", f"हो गया: {title} अब urgent है।", "urgent", about=[item["id"]])


# ---------------------------------------------------------------------------------------------------- asking about one
def _about(user, said: str, include_private: bool, s: str) -> dict | None:
    """"Verma ji wali kab hai", "kiske saath rakhi hai ye meeting", "Mehta ji wali meeting kis baare mein hai"."""
    which = "with" if _Q_WITH.search(s) else "about" if _Q_ABOUT.search(s) else "when" if _Q_WHEN.search(s) else ""
    if not which:
        return None
    rest = {"with": _Q_WITH, "about": _Q_ABOUT, "when": _Q_WHEN}[which].sub(" ", s)
    rest = " ".join(_Q_TAIL.sub(" ", rest).split())
    return about_item(user, said, include_private, rest, which, pointed=bool(_FOCUS_WORDS.search(s)))


def about_item(user, said: str, include_private: bool, rest: str, which: str, pointed: bool = False) -> dict | None:
    """When / with whom / about what one item is: `rest` names it (or points at the one just discussed), `which` is the
    question (the reader's reading, or the shape above). None when no single item fits."""
    if which not in ("when", "with", "about"):
        return None
    rest = " ".join((rest or "").split())
    act, t = _turn(user, said, include_private)
    if not rest or _PRONOUN.match(rest) or pointed:
        f = _focus(user)
        item = t.item(f["id"]) if f else None
        item = _seen(t, item) if item else None
        several: list = []
    else:
        item, several, _words = _target(t, rest)
    if several:
        rows = [t.facts.brief(m) for m in several[:4]]
        named_en = "; ".join(f"{b['title']}: {act._when(b['start'][:10], b['start'][11:])['when']}" if b.get("start") else b["title"] for b in rows)  # noqa: SLF001
        named_hi = "; ".join(f"{b['title']}: {act._when(b['start'][:10], b['start'][11:])['when_hi']}" if b.get("start") else b["title"] for b in rows)  # noqa: SLF001
        return _finish(act, t, user, said, f"{len(rows)}: {named_en}.", f"{len(rows)}: {named_hi}।", "about", about=[str(m["id"]) for m in several[:4]])
    if item is None:
        return None
    b = t.facts.brief(item)
    title = _title(item)
    when, when_hi = ("", "")
    if b.get("start"):
        labels = act._when(b["start"][:10], b["start"][11:])  # noqa: SLF001
        when, when_hi = labels["when"], labels["when_hi"]
    elif b.get("when"):
        when = when_hi = str(b["when"])
    if which == "with":
        who = str((item.get("assignee") or {}).get("staff_name") or "")
        en = f"{title}" + (f", with {who}" if who else "") + (f", {when}." if when else ".")
        hi = f"{title}" + (f", {who} के साथ" if who else "") + (f", {when_hi}।" if when_hi else "।")
    elif which == "about":
        notes = " ".join(str(item.get("notes") or item.get("description") or "").split())[:160]
        en = f"{title}" + (f": {notes}" if notes else "") + (f" ({when})." if when else ".")
        hi = f"{title}" + (f": {notes}" if notes else "") + (f" ({when_hi})।" if when_hi else "।")
    else:
        if not when:
            en, hi = f"{title} has no time yet.", f"{title} का अभी कोई समय नहीं है।"
        else:
            en, hi = f"{title}: {when}.", f"{title}: {when_hi}।"
    return _finish(act, t, user, said, en, hi, "about", about=[item["id"]])


# ---------------------------------------------------------------------------------------------------- clashes
# The answer to a clash JARVIS just asked about, read by code (10 Dec 2026): "haan" takes the time it offered, "nahi"
# leaves things as they are, "wahin rakho" / "phir bhi" keeps the asked time, "baaki aage kar do" moves the others on.
# The plan stored with the question is run with its own checks (the versions, the clash check after making room).
_ANS_YES = re.compile(r"^(?:haan|haa|ha|han|hn|hmm+|ji|ji haan|haan ji|yes|yeah|yep|ok|okay|theek hai|thik hai|theek|chalega|kar do|kardo|rakh do|"
                      r"done|sure|bilkul|हाँ|हां|हा|जी|जी हाँ|ठीक है|चलेगा|कर दो|रख दो|बिल्कुल)(?:[\s,]+(?:ji|sir|please|kar do|rakh do|haan|theek hai|"
                      r"chalega|जी|सर|कर दो|रख दो))*$", re.IGNORECASE)
_ANS_NO = re.compile(r"^(?:nahi|nahin|nhi|nai|no|nope|mat|rehne do|rahne do|chhodo|chodo|jane do|jaane do|nahi rehne do|koi baat nahi|"
                     r"नहीं|नही|रहने दो|छोड़ो|जाने दो|मत)(?:[\s,]+(?:ji|sir|rehne do|jaane do|रहने दो|जी|सर))*$", re.IGNORECASE)
_ANS_ROOM = re.compile(r"\b(?:aage kar do|aage karo|aage khisak|aage khiska|baaki aage|baki aage|dusri aage|doosri aage|baaki shift|"
                       r"baaki ko aage)\b|आगे कर दो|बाकी आगे", re.IGNORECASE)


def open_ask(user) -> PendingAsk | None:
    """The brain's question still waiting on an answer, if any."""
    return PendingAsk.objects.filter(user=user, status=PendingAsk.Status.OPEN, expires_at__gt=tu.now_local()).order_by("-created_at").first()


def _clash_answer(user, said: str, include_private: bool) -> dict | None:
    row = open_ask(user)
    if row is None or row.kind != PendingAsk.Kind.CLASH:
        return None
    from . import act, hinglish  # noqa: PLC0415 — act builds on this module's neighbours
    words = " ".join(re.sub(r"[,.!?।]", " ", hinglish.normalise(said or "")).split())
    if re.search(r"\d", words):
        return None  # a time of his own ("nahi, 12 baje kar do"): the brain reads it with the question in front of it
    if _ANS_NO.match(words):
        answer = {"decision": "no"}
    elif _ANS_ROOM.search(words):
        answer = {"decision": "yes", "option": "make_room"}
    elif act._FORCE_WORDS.search(words) and len(words.split()) <= 6:  # noqa: SLF001
        answer = {"decision": "yes", "option": "force"}
    elif _ANS_YES.match(words):
        answer = {"decision": "yes", "option": "suggested"}
    else:
        return None
    act_mod, t = _turn(user, said, include_private)
    if t.ask_row is None or t.ask_row.kind != PendingAsk.Kind.CLASH:
        return None
    # The plan's items are taken as seen at their versions now: the plan itself checks that none of them moved since
    # the question was asked (act._plan_changed), so nothing acts on an old picture.
    plan = t.ask_row.plan or {}
    for sid in [plan.get("target")] + list(plan.get("blockers") or []):
        item = t.item(str(sid)) if sid else None
        if item:
            _seen(t, item)
    facts = act_mod._answer_asked(t, answer)  # noqa: SLF001
    if not isinstance(facts, dict) or facts.get("error") or facts.get("changed") or facts.get("clash"):
        log.info("task lane clash answer stepped aside: %s", (facts or {}).get("error") or (facts or {}).get("note") if isinstance(facts, dict) else "no facts")
        return None
    if answer["decision"] == "no":
        en, hi = "Okay, left as it was.", "ठीक है, जैसा था वैसा रहने दिया।"
    else:
        title, when, when_hi = facts.get("title") or "it", facts.get("when") or "", facts.get("when_hi") or ""
        en = f"Done: {title}{', ' + when if when else ''}."
        hi = f"हो गया: {title}{', ' + when_hi if when_hi else ''}।"
    return _finish(act_mod, t, user, said, en, hi, "clash_answer", about=[str(facts["id"])] if facts.get("id") else [])


# The answer to an offer JARVIS just made (core/suggest.py, 12 Dec 2026, his ask: "listen properly ... make it
# bulletproof"): the whole sentence is a yes (or a no) in any of these words, read by code; a yes or no with more words
# after it ("haan, par 4 baje") is the brain's, with the offer in front of it; anything else is another subject, and
# the offer lapses quietly.
# ("Thank you" is not a filler here: "ok thank you" may be a yes or a polite no — the brain reads it, offer in front.)
_FILLER = ("sir", "please", "plz", "ji", "सर", "प्लीज़", "प्लीज", "जी")
_YES_WORDS = ("haan ji", "ji haan", "ji", "जी", "haan", "haa", "han", "hn", "ha", "hmm", "yes", "yeah", "yep", "yup", "ok", "okay", "theek hai",
              "thik hai", "theek", "thik", "chalega", "chalo", "bilkul", "zaroor", "jaroor", "jarur", "sure", "done", "kar do", "kardo",
              "kar dijiye", "kar dijie", "kar dena", "kar dijiyega", "rakh do", "rakh dijiye", "rakh dena", "bhej do", "bhej dijiye",
              "bhej dena", "schedule kar do", "schedule kardo", "schedule kar dijiye", "do it", "go ahead",
              "हाँ जी", "जी हाँ", "हाँ", "हां", "हा", "हम्म", "ठीक है", "चलेगा", "चलो", "बिल्कुल", "ज़रूर", "जरूर", "कर दो", "कर दीजिए",
              "कर दीजिये", "कर देना", "रख दो", "रख दीजिए", "रख दीजिये", "भेज दो", "भेज दीजिए", "भेज दीजिये", "शेड्यूल कर दो",
              "शेड्यूल कर दीजिए")
_NO_WORDS = ("nahi ji", "nahi", "nahin", "nhi", "nai", "no", "nope", "mat", "mat karo", "rehne do", "rahne do", "chhodo", "chodo",
             "jane do", "jaane do", "abhi nahi", "baad mein", "baad me", "later", "not now", "no thanks", "no thank you", "zarurat nahi", "jarurat nahi",
             "koi zarurat nahi", "नहीं", "नही", "मत", "मत करो", "रहने दो", "छोड़ो", "जाने दो", "अभी नहीं", "बाद में", "ज़रूरत नहीं",
             "जरूरत नहीं", "कोई ज़रूरत नहीं")


def _phrases(words: tuple) -> list[tuple[str, ...]]:
    return sorted({tuple(w.split()) for w in words}, key=len, reverse=True)


_YES_P, _NO_P, _FILLER_P = _phrases(_YES_WORDS), _phrases(_NO_WORDS), _phrases(_FILLER)


def _whole(tokens: list[str], real: list[tuple[str, ...]]) -> bool:
    """Every word is one of `real` or a filler, with at least one of `real`."""
    i, found = 0, False
    while i < len(tokens):
        for p in real + _FILLER_P:
            if tuple(tokens[i:i + len(p)]) == p:
                found = found or p in real
                i += len(p)
                break
        else:
            return False
    return found


def _starts(tokens: list[str], real: list[tuple[str, ...]]) -> bool:
    return any(tuple(tokens[:len(p)]) == p for p in real)


def offer_reading(said: str) -> str:
    """"yes", "no", "more" (a yes / no with more words, or a time of his own: the brain's), or "" (another subject)."""
    from . import hinglish  # noqa: PLC0415
    tokens = " ".join(re.sub(r"[,.!?।？]", " ", hinglish.normalise(said or "").lower()).split()).split()
    if not tokens:
        return ""
    if _whole(tokens, _YES_P):
        return "yes"
    if _whole(tokens, _NO_P):
        return "no"
    if _starts(tokens, _YES_P) or _starts(tokens, _NO_P) or (re.search(r"\d", " ".join(tokens)) and len(tokens) <= 6):
        return "more"
    return ""


def offer_answer(user, said: str, include_private: bool) -> dict | None:
    """His answer to the offer JARVIS just made: a yes carries it out once (checked again first), a no drops it, and
    another subject lets it lapse (None then: the sentence is read as it would have been)."""
    from . import suggest  # noqa: PLC0415
    row = open_ask(user)
    if not suggest.is_offer(row):
        return None
    reading = offer_reading(said)
    if reading == "more":
        return None  # the brain reads it with the offer in front of it (act: <asked kind="confirm">)
    act_mod, t = _turn(user, said, include_private)
    if t.ask_row is None or t.ask_row.pk != row.pk:
        return None
    plan = row.plan or {}
    if reading == "":
        act_mod._close_ask(row, PendingAsk.Status.EXPIRED)  # noqa: SLF001 — another subject: the offer lapses, nothing said about it
        t.ask_row = None
        log.info("offer lapsed (another subject): %r", said[:80])
        return None
    act_mod._close_ask(row, PendingAsk.Status.ANSWERED)  # noqa: SLF001 — answered once: a second "haan" is not this one
    t.ask_row = None
    if reading == "no":
        suggest.answered(user, plan, yes=False)
        return _finish(act_mod, t, user, said, "Okay.", "ठीक है।", "offer_no")
    args = (plan.get("then") or {}).get("args") or {}
    facts = suggest.carry_out(t, args)
    suggest.answered(user, plan, yes=True)
    en, hi = str(facts.get("said") or "").strip(), str(facts.get("said_hi") or "").strip()
    if not (en or hi):
        en, hi = ("Sorry, that could not be done.", "माफ़ कीजिए, ये नहीं हो पाया।") if facts.get("done") is not True else ("Done.", "हो गया।")
    log.info("offer answered yes: %s -> %s", plan.get("offer"), "done" if facts.get("done") is True else facts.get("error"))
    return _finish(act_mod, t, user, said, en, hi, "offer_yes", about=[str(args.get("id"))] if args.get("kind") == "fit" and facts.get("done") else [])


def clash_offer(user, said: str, include_private: bool, day: date) -> tuple[str, str] | None:
    """Two meetings at once on `day` (10 Dec 2026: "dono 10 baje hain" was said and left there): a line that says so
    and offers to move the second to the next free time, with the clash question opened on that plan, so "haan" next
    does it (_clash_answer). None when the day has no clash, or nothing free is found."""
    from . import scheduling  # noqa: PLC0415
    prefs = services.get_prefs(user)
    pairs = [(a, b) for a, b in scheduling.overlapping_pairs(user, day, prefs)
             if a.get("id") and b.get("id") and not a.get("routine") and not b.get("routine")
             and a.get("kind") in (Kind.MEETING, Kind.CALL) and b.get("kind") in (Kind.MEETING, Kind.CALL)]
    if not pairs:
        return None
    a, b = pairs[0]
    act_mod, t = _turn(user, said, include_private)
    item = t.item(b["id"])
    if item is None or t.item(a["id"]) is None:
        return None  # one of them is private and the phone is locked: never named
    start = tu.to_local(b["start"])
    minutes = max(5, int((b["end"] - b["start"]).total_seconds() // 60))
    review = scheduling.review(user, kind=b["kind"], due_date=start.date().isoformat(), due_time=start.strftime("%H:%M"), minutes=minutes,
                               prefs=prefs, exclude_ids=[b["id"]])
    if not review.get("clashes") or not review.get("suggested"):
        return None
    _seen(t, item)
    fact = act_mod._clash(t, review, "move_item", {"id": b["id"], "date": start.date().isoformat(), "time": start.strftime("%H:%M")}, item)  # noqa: SLF001
    sug = fact.get("suggested") or {}
    at, at_hi = tu.fmt_time(start), tu.fmt_time_hi(start)
    en = f" {a['title']} and {b['title']} are both at {at}. Shall I move {b['title']} to {sug.get('when', '')}?"
    hi = f" {a['title']} और {b['title']} दोनों {at_hi} हैं। {b['title']} को {sug.get('when_hi', '')} कर दूँ?"
    try:
        act_mod._settle_asks(t, {"say": hi.strip()})  # noqa: SLF001 — the clash question, with its plan, is now open
        act_mod._save_state(t, {"about": [str(b["id"])]})  # noqa: SLF001 — "isko" = the one offered to move
    except Exception:  # noqa: BLE001 — the list stands even when the offer cannot be kept
        log.exception("clash offer could not be kept")
        return None
    log.info("clash offer on %s: %r and %r", day.isoformat(), a["title"], b["title"])
    return en, hi


def _end(user, said: str, include_private: bool) -> dict | None:
    """"Bas", "thank you": the engine's own end of the conversation (the phone rests the line on its "end" action)."""
    from . import assistant, livevoice  # noqa: PLC0415 — both build on this module's neighbours
    cmd = livevoice.cmd_for(user, "end", {"said": said})
    cmd.pop("_said", None)
    draft = assistant.build_draft(user, said, include_private=include_private, cmd=cmd, lanes=False)
    if draft.get("action") != "end":
        return None
    log.info("task lane end: %r", said[:40])
    return draft


# ---------------------------------------------------------------------------------------------------- lists and cards
def _pending(user, said: str, include_private: bool) -> dict:
    act, t = _turn(user, said, include_private)
    late = [t.facts.brief(i) for i in (t.facts.dash.get("overdue") or []) if t.facts.keep(i)]
    if not late:
        return _finish(act, t, user, said, "Nothing pending from earlier.", "पहले का कुछ pending नहीं है।", "pending")
    rows = late[:LISTED]
    parts_en = [b["title"] + (f" ({b['when']})" if b.get("when") else "") for b in rows]
    parts_hi = [b["title"] + (f" ({b['when']})" if b.get("when") else "") for b in rows]
    more = len(late) - len(rows)
    en = f"{len(late)} pending from earlier: " + ", ".join(parts_en) + (f", and {more} more." if more else ".")
    hi = f"पहले के {len(late)} pending हैं: " + ", ".join(parts_hi) + (f", और {more}।" if more else "।")
    t.list_ids = [str(b["id"]) for b in late]
    # One offer at the end (core/suggest.py, 12 Dec 2026, his ask): the late work that fits his free time, put there on a yes.
    tip = quick.offer_tip(t.facts)
    if tip is not None:
        en, hi = f"{en} {tip.en}", f"{hi} {tip.hi}"
    draft = _finish(act, t, user, said, en, hi, "pending", about=[str(b["id"]) for b in rows])
    if tip is not None:
        from . import suggest  # noqa: PLC0415
        try:
            suggest.keep_offer(user, tip.offer, draft["speak_text"])
            suggest.remember(user, tip)
        except Exception:  # noqa: BLE001 — the answer stands; "haan" next goes to the brain with the thread
            log.exception("pending: the offer could not be kept")
    return draft


# ---------------------------------------------------------------------------------------------------- the second set
def _span_dates(span: str, today):
    """(first day, last day, English label, Hindi label, card kind) for "is hafte", "next week", "is mahine", "December"."""
    low = " ".join((span or "").lower().split())
    ahead = bool(re.search(r"\b(?:agle|agla|next|coming|aane wale)\b|अगले|आने वाले", low))
    if re.search(r"hafte|week|हफ्ते|हफ़्ते|सप्ताह", low):
        monday = today - timedelta(days=today.weekday())
        if ahead:
            monday += timedelta(days=7)
            return monday, monday + timedelta(days=6), "next week", "अगले हफ्ते", "week"
        return monday, monday + timedelta(days=6), "this week", "इस हफ्ते", "week"
    if re.search(r"mahine|month|महीने|माह", low):
        first = today.replace(day=1)
        if ahead:
            first = (first + timedelta(days=32)).replace(day=1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        return first, last, ("next month" if ahead else "this month"), ("अगले महीने" if ahead else "इस महीने"), "upcoming"
    month = next((n for w, n in _MONTHS.items() if re.search(rf"\b{w}\b", low)), 0)
    if not month:
        return None
    year = today.year if month >= today.month else today.year + 1
    first = date(year, month, 1)
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return first, last, first.strftime("%B"), quick._HI_MONTHS[month - 1], "upcoming"  # noqa: SLF001


def _items_between(t, first, last) -> list[dict]:
    """The speaker's own open items with a day in the range, as briefs (each with its "day"), in time order; late ones
    excluded."""
    out = []
    for i in t.facts.own():
        b = t.facts.brief(i)
        on = (b.get("start") or "")[:10] or str(i.get("due_date") or "")
        if not on:
            continue
        try:
            d = date.fromisoformat(on)
        except ValueError:
            continue
        if first <= d <= last and not b.get("overdue"):
            b["day"] = on
            out.append((on + " " + (b.get("start") or "")[11:], b))
    out.sort(key=lambda p: p[0])
    return [b for _k, b in out]


def _day_label(iso: str, today) -> tuple[str, str]:
    d = date.fromisoformat(iso)
    if d == today:
        return "today", "आज"
    if d == today + timedelta(days=1):
        return "tomorrow", "कल"
    if d == today - timedelta(days=1):
        return "yesterday", "कल"
    return d.strftime("%a %d"), f"{_HI_DAY_SHORT[d.weekday()]} {d.day}"


def _span(user, said: str, include_private: bool, span: str, what: str, count_only: bool = False) -> dict | None:
    act, t = _turn(user, said, include_private)
    dates = _span_dates(span, t.facts.today)
    if dates is None:
        return None
    first, last, en_span, hi_span, card = dates
    items = _items_between(t, first, last)
    low = (what or "").lower()
    if low.startswith(("meeting", "मीटिंग")):
        items = [b for b in items if b["kind"] == "MEETING"]
        noun_en, noun_hi = "meeting", "मीटिंग"
    elif low.startswith(("call", "कॉल")):
        items = [b for b in items if b["kind"] == "CALL"]
        noun_en, noun_hi = "call", "कॉल"
    elif low.startswith(("task", "kaam", "काम")):
        items = [b for b in items if b["kind"] not in ("MEETING", "CALL")]
        noun_en, noun_hi = "task", "काम"
    else:
        noun_en, noun_hi = "item", "काम"
    n = len(items)
    if not n:
        return _finish(act, t, user, said, f"Nothing {en_span}." if noun_en == "item" else f"No {noun_en}s {en_span}.",
                       f"{hi_span} कुछ नहीं है।" if noun_en == "item" else f"{hi_span} कोई {noun_hi} नहीं है।", "span")
    if count_only:
        return _finish(act, t, user, said, f"{n} {noun_en}{'s' if n != 1 else ''} {en_span}.", f"{hi_span} {n} {noun_hi} {'हैं' if n != 1 else 'है'}।", "span")
    # Day by day: "This week: 9 items: today 4, tomorrow 1, Thu 2, Fri 1, Sat 1."
    by_day: dict[str, int] = {}
    for b in items:
        by_day[b["day"]] = by_day.get(b["day"], 0) + 1
    parts_en = [f"{_day_label(d, t.facts.today)[0]} {c}" for d, c in sorted(by_day.items())][:8]
    parts_hi = [f"{_day_label(d, t.facts.today)[1]} {c}" for d, c in sorted(by_day.items())][:8]
    en = f"{en_span.capitalize()}: {n} {noun_en}{'s' if n != 1 else ''}: " + ", ".join(parts_en) + "."
    hi = f"{hi_span} {n} {noun_hi}: " + ", ".join(parts_hi) + "।"
    t.list_ids = [str(b["id"]) for b in items]
    return _finish(act, t, user, said, en, hi, "span", about=[str(b["id"]) for b in items[:5]], show=card)


def _biggest(user, said: str, include_private: bool, span: str) -> dict | None:
    """"Is mahine ka sabse bada kaam kya hai": the highest priority first, then the longest, then the earliest."""
    act, t = _turn(user, said, include_private)
    dates = _span_dates(span, t.facts.today)
    if dates is None:
        return None
    first, last, en_span, hi_span, _card = dates
    items = _items_between(t, first, last)
    if not items:
        return _finish(act, t, user, said, f"Nothing {en_span}.", f"{hi_span} कुछ नहीं है।", "biggest")
    rank = {Priority.URGENT: 0, Priority.HIGH: 1, Priority.NORMAL: 2, Priority.LOW: 3}
    top = sorted(items, key=lambda b: (rank.get(b.get("priority"), 2), -int(b.get("minutes") or 0), b.get("start") or "9"))[0]
    when, when_hi = ("", "")
    if top.get("start"):
        labels = act._when(top["start"][:10], top["start"][11:])  # noqa: SLF001
        when, when_hi = labels["when"], labels["when_hi"]
    return _finish(act, t, user, said, f"{top['title']}" + (f", {when}." if when else "."), f"{top['title']}" + (f", {when_hi}।" if when_hi else "।"),
                   "biggest", about=[str(top["id"])])


def _done_list(user, said: str, include_private: bool, day_words: str, whole: str) -> dict | None:
    """"Aaj kya kya ho gaya", "kal kya ho gaya tha", "parson kya hua tha", "is hafte kya kya ho gaya": the speaker's own
    items finished then. The day is read from the whole sentence, so its tense decides ("kal … tha" is yesterday)."""
    act, t = _turn(user, said, include_private)
    today = t.facts.today
    low = " ".join((day_words or "").lower().split())
    if re.search(r"hafte|week|हफ्ते|हफ़्ते|सप्ताह", low):
        first, last = today - timedelta(days=today.weekday()), today
        en_span, hi_span = "this week", "इस हफ्ते"
    elif re.search(r"mahine|month|महीने", low):
        first, last = today.replace(day=1), today
        en_span, hi_span = "this month", "इस महीने"
    else:
        found = dayresolve.resolve_day(whole, t.facts.now, is_write=False)
        if found:
            d = found[0].date if found[0].direction != "future" else today - (found[0].date - today)
        elif re.search(r"\b(?:teen|3)\s*din\s*pehle|तीन\s*दिन\s*पहले", low):
            d = today - timedelta(days=3)
        elif re.search(r"\b(?:do|2)\s*din\s*pehle|दो\s*दिन\s*पहले", low):
            d = today - timedelta(days=2)
        elif not low:
            d = today
        else:
            return None
        first = last = d
        if d >= today - timedelta(days=1):
            en_span, hi_span = _day_label(d.isoformat(), today)
        else:
            en_span, hi_span = d.strftime("on %a %d %b"), f"{_HI_DAY_SHORT[d.weekday()]} {d.day} को"
    start_dt = tu.combine_local(first, dtime(0, 0))
    end_dt = tu.combine_local(last + timedelta(days=1), dtime(0, 0))
    rows = list(PrivateTask.objects.filter(owner=user, status=Status.COMPLETED, completed_at__gte=start_dt, completed_at__lt=end_dt).order_by("completed_at"))
    if not rows:
        return _finish(act, t, user, said, f"Nothing got done {en_span}.", f"{hi_span} कुछ पूरा नहीं हुआ।", "done_list")
    titles = [r.title for r in rows][:LISTED]
    more = len(rows) - len(titles)
    en = f"{len(rows)} done {en_span}: " + ", ".join(titles) + (f", and {more} more." if more else ".")
    hi = f"{hi_span} {len(rows)} पूरे हुए: " + ", ".join(titles) + (f", और {more}।" if more else "।")
    return _finish(act, t, user, said, en, hi, "done_list")


def _at_time(user, said: str, include_private: bool, day_word: str, time_words: str) -> dict | None:
    """"Aaj 12 baje kya hai": the items at that moment of that day."""
    from . import livevoice  # noqa: PLC0415
    act, t = _turn(user, said, include_private)
    read = livevoice.when_from_words(f"{day_word} {time_words}")
    tm = read.get("due_time") or ""
    if not tm:
        return None
    day = quick._day_for(day_word.lower(), t.facts.today)  # noqa: SLF001
    items = [b for b in _items_between(t, day, day) if b.get("start") and b["start"][11:16] == tm]
    if not items:
        # Anything running then (a meeting that started earlier and is still on)?
        items = [b for b in _items_between(t, day, day) if b.get("start") and b["start"][11:16] <= tm < (b.get("end") or "00:00")]
    en_day, hi_day = _day_label(day.isoformat(), t.facts.today)
    labels = act._when(day.isoformat(), tm)  # noqa: SLF001
    if not items:
        return _finish(act, t, user, said, f"Nothing {labels['when']}.", f"{labels['when_hi']} कुछ नहीं है।", "at_time")
    names = "; ".join(b["title"] for b in items[:3])
    return _finish(act, t, user, said, f"{names}, {labels['when']}.", f"{labels['when_hi']}: {names}।", "at_time", about=[str(b["id"]) for b in items[:3]])


def _urgent_list(user, said: str, include_private: bool, day_word: str) -> dict:
    act, t = _turn(user, said, include_private)
    day = quick._day_for(day_word.lower(), t.facts.today)  # noqa: SLF001
    items = [b for b in _items_between(t, day, day) if b.get("priority") == Priority.URGENT]
    late = [t.facts.brief(i) for i in (t.facts.dash.get("overdue") or []) if t.facts.keep(i) and i.get("priority") == Priority.URGENT] if day == t.facts.today else []
    items += [b for b in late if b["id"] not in {x["id"] for x in items}]
    en_day, hi_day = _day_label(day.isoformat(), t.facts.today)
    if not items:
        return _finish(act, t, user, said, f"Nothing urgent {en_day}.", f"{hi_day} कुछ urgent नहीं है।", "urgent_list")
    names = "; ".join(b["title"] for b in items[:LISTED])
    more = len(items) - min(len(items), LISTED)
    en = f"{len(items)} urgent {en_day}: {names}" + (f", and {more} more." if more else ".")
    hi = f"{hi_day} {len(items)} urgent: {names}" + (f", और {more}।" if more else "।")
    t.list_ids = [str(b["id"]) for b in items]
    return _finish(act, t, user, said, en, hi, "urgent_list", about=[str(b["id"]) for b in items[:LISTED]])


def _first_last(user, said: str, include_private: bool, day_word: str, which: str, what: str) -> dict:
    """"Pehli meeting kab hai", "aaj ka aakhri kaam kya hai": the first or the last timed item of the day."""
    act, t = _turn(user, said, include_private)
    day = quick._day_for(day_word.lower(), t.facts.today)  # noqa: SLF001
    items = [b for b in _items_between(t, day, day) if b.get("start")]
    if what.startswith(("meeting", "मीटिंग")):
        items = [b for b in items if b["kind"] in ("MEETING", "CALL")]
    elif what.startswith(("call", "कॉल")):
        items = [b for b in items if b["kind"] == "CALL"]
    en_day, hi_day = _day_label(day.isoformat(), t.facts.today)
    if not items:
        return _finish(act, t, user, said, f"No timed item {en_day}.", f"{hi_day} कोई समय वाला काम नहीं है।", "first_last")
    b = items[0] if which in ("pehli", "pehla", "first", "पहली", "पहला") else items[-1]
    labels = act._when(b["start"][:10], b["start"][11:])  # noqa: SLF001
    t.list_ids = [str(x["id"]) for x in items]
    return _finish(act, t, user, said, f"{b['title']}, {labels['when']}.", f"{b['title']}, {labels['when_hi']}।", "first_last", about=[str(b["id"])])


def _after(user, said: str, include_private: bool) -> dict | None:
    """"Uske baad kya hai": the next timed item after the one in focus."""
    from . import ask  # noqa: PLC0415 — ask builds on this module's neighbours
    act, t = _turn(user, said, include_private)
    f = _focus(user)
    if not f:
        return None
    found = ask._next_up(t.facts, {"count": 1, "after_id": str(f["id"])})["items"]  # noqa: SLF001
    if not found:
        return _finish(act, t, user, said, "Nothing after that.", "उसके बाद कुछ नहीं है।", "after")
    b = found[0]
    labels = act._when(b["start"][:10], b["start"][11:])  # noqa: SLF001
    return _finish(act, t, user, said, f"{b['title']}, {labels['when']}.", f"{b['title']}, {labels['when_hi']}।", "after", about=[str(b["id"])])


def _amount(user, said: str, include_private: bool, target_text: str) -> dict | None:
    """"Electricity bill kitna hai", "GST file karne ka kitna hai": the amount on the item named."""
    act, t = _turn(user, said, include_private)
    item, several, _words = _target(t, target_text)
    if item is None or several:
        return None
    b = t.facts.brief(item)
    amount = str(b.get("amount") or "")
    if not amount:
        return None  # no amount on it: the model's (it may be elsewhere)
    when, when_hi = ("", "")
    if b.get("start"):
        labels = act._when(b["start"][:10], b["start"][11:])  # noqa: SLF001
        when, when_hi = labels["when"], labels["when_hi"]
    elif b.get("when"):
        when = when_hi = str(b["when"])
    return _finish(act, t, user, said, f"{amount}" + (f", {when}." if when else "."), f"{amount}" + (f", {when_hi}।" if when_hi else "।"), "amount", about=[item["id"]])


def _who(user, said: str, include_private: bool, name: str) -> dict | None:
    """"Gupta ji kaun hain": a saved contact's note, or a team member's role; otherwise the model's (staff, memory)."""
    act, t = _turn(user, said, include_private)
    key = services.norm_person(name)
    if not key:
        return None
    for c in Contact.objects.filter(owner=user)[:services.CONTACT_LIMIT]:
        if services.norm_person(c.name) == key:
            note = " ".join((c.note or "").split())
            if not note:
                return None
            return _finish(act, t, user, said, f"{c.name}: {note}.", f"{c.name}: {note}।", "who")
    people = services.find_people(name, exclude=None).get("people") or []
    if len(people) == 1:
        u = people[0]
        role = " ".join(x for x in (u.title_label or "", f"({u.department})" if getattr(u, "department", "") else "") if x)
        if role:
            return _finish(act, t, user, said, f"{u.spoken_name}, {role}.", f"{u.spoken_name}, {role}।", "who")
    return None


def _show(user, said: str, include_private: bool, kind: str) -> dict | None:
    act, t = _turn(user, said, include_private)
    draft = _finish(act, t, user, said, "Here it is.", "ये रही।", "show", show=kind)
    if not draft.get("view"):
        return None  # the card could not be built: the model's
    return draft
