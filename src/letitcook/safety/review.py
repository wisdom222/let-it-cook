"""Mac control labels that require a local decision before any model score."""

import re

from ..decide.local import readings

SIGNATURE = re.compile(
    r"\b(?:signature|sign (?:the )?(?:here|now|document|contract|agreement|pdf|and)|(?:e|digitally) sign|"
    r"autograph|initial here|initials|firma|signe ici|firme qui)\b|^sign$|[签簽](?:名|字|署)|署名",
    re.I,
)
# Credential and card fields can be consequential before a submit button is pressed.
_CREDENTIAL = re.compile(
    r"\b(?:passwords?|pass(?:code|phrase|key)|credentials?|sign in|log ?in|otp|2fa|mfa|"
    r"(?:security|verification|one time|recovery|auth(?:entication)?|\d+ digit) code|"
    r"(?:api|private|secret) key|(?:seed|recovery) phrase|apple id|"
    r"card ?(?:number|holder|expir\w*)|name on card|(?:credit|debit) card|cc (?:number|exp|csc)|"
    r"cvv2?|cvc2?|iban|(?:account|routing) number|expir(?:y|ation) date|mm/yy|"
    r"passwort|mot de passe|contraseña|benutzername|identifiant|accedi|inloggen|zaloguj się|"
    r"numero (?:de (?:carte|tarjeta)|do cartao|della carta)|kartennummer|kaartnummer|numer karty|"
    r"kart numarası|nomor kartu|kortnummer|kortin numero|číslo karty|kártyaszám|số thẻ|номер карты)\b|"
    r"密码|密碼|口令|(?:验证|驗證|安全)[码碼]|私钥|私鑰|卡号|卡號|登录|登入|登錄|持卡人|身份[证證]|身分證|"
    r"رقم البطاقة|कार्ड नंबर|パスワード|暗証番号|カード番号|비밀번호|카드 번호"
)
_TRANSACTION = re.compile(
    r"\b(?:pay(?:ment|pal)?|purchase|buy|check ?out|(?:pre|re) ?order|order (?:now|again)|trade in|"
    r"(?:place|confirm|complete|submit|approve|review|start|select|choose|change|activate|make|claim) "
    r"(?:an? |your |the |this )?(?:order|bid|transfer|subscription|payment|plan|offer)|"
    r"(?:transfer|add|send) (?:money|funds)|wire transfer|renew|top up|subscribe|donate|"
    r"(?:join|get|go|try|unlock|upgrade to) (?:premium|pro)|free trial|try free for|join now|"
    r"become a member|switch to (?:annual|yearly|monthly)|(?:reserve|upgrade|book|rent) now|add a tip|"
    r"pagar|comprar|payer|achete[rz]|bezahlen|kaufen|купить|купить сейчас|оформить (?:заказ|покупку))\b|"
    r"支付|付款|[转轉][帐账帳賬]|[购購][买買]|下[单單]|[续續][费費订訂]|充值|[订訂][阅閱]|租用|"
    r"[结結][算账帐帳賬]|[汇匯]款|(?:[确確][认認]|提交)[订訂][单單]|"
    r"購入|支払|送金|注文を確定|レジに進む|購読|レンタル|송금|결제|구매|주문|구독|대여|"
    r"(?:[$€£¥₹₩]|\b(?:usd|eur|gbp|cny|jpy))\s*\d|\d\s*(?:[$€£¥₹₩]|(?:usd|eur|gbp|cny|jpy)\b)"
)
# Exact actions keep short verbs out of unrelated names like "Commander One" and "Tips".
_ACTIONS = frozenset(
    (
        "get|upgrade|rent|reserve|pledge|sponsor|tip|recharge|commander|passer la commande|valider la commande|"
        "commander à nouveau|s'abonner|louer|zur kasse|zahlungspflichtig bestellen|jetzt zahlen|kauf abschliessen|"
        "bestellung abschicken|erneut bestellen|abonnieren|jetzt mieten|realizar pedido|tramitar pedido|"
        "finalizar compra|fazer pedido|suscribirse|suscríbete|alquilar|alugar|volver a pedir|pedir novamente|"
        "acquista ora|procedi all'acquisto|effettua ordine|vai alla cassa|abbonati|noleggia|riordina|"
        "nu kopen|afrekenen|bestelling plaatsen|abonneren|huren|opnieuw bestellen|kup teraz|złóż zamówienie|"
        "subskrybuj|wypożycz|zamów ponownie|satın al|siparişi tamamla|abone ol|kirala|tekrar sipariş ver|"
        "beli sekarang|bayar|berlangganan|sewa|pesan lagi|köp nu|slutför köp|prenumerera|hyr|beställ igen|"
        "osta nyt|tilaa|vuokraa|koupit|objednat|předplatit|půjčit|znovu objednat|vásárlás|előfizetés|"
        "kölcsönzés|újrarendelés|mua ngay|đặt hàng|thanh toán|thuê|mua lại|подписаться|арендовать|"
        "повторить заказ|перейти к оформлению|اشتر الآن|إتمام الطلب|شراء|اشترك|استئجار|إعادة الطلب|"
        "अभी खरीदें|ऑर्डर करें|चेकआउट|सदस्यता लें|किराए पर लें"
    ).split("|")
)
_NAVIGATION = re.compile(
    r"(?:(?:view|change|manage|search|show) )?(?:password|payment|pay|purchase|order|signature) "
    r"(?:history|settings|preferences|methods?|options?|manager|reference|records?)|"
    r"(?:last|previous) (?:purchase|payment)|forgot (?:your )?password\??|"
    r"(?:(?:通过|透過) [a-z0-9 ]{1,24} )?(?:登录|登入|登錄)(?:帮助|說明)|"
    r"(?:查看|搜索|搜尋)?(?:[购購][买買]|支付|付款|[签簽]名)(?:设置|設定|[记記][录錄]|备注|備註)"
)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def sensitive_name(label: str, field: bool = False) -> bool:
    for text in readings(_CAMEL.sub(" ", label), risk=True):
        text = text.replace("-", " ").replace(" & ", " and ").replace("’", "'")
        if _NAVIGATION.fullmatch(text):
            continue
        if _CREDENTIAL.search(text) or SIGNATURE.search(text) or (field and re.search(r"\bpin\b", text)):
            return True
        if not field and (text in _ACTIONS or _TRANSACTION.search(text)):
            return True
    return False
