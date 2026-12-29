"""List and field counters (MS-OSHARED §2.2.1.3 MSONFC).

Character sets follow ECMA-376-1 §17.18.59 with Word's MS-OI29500 exceptions.
"""

from __future__ import annotations

from string import ascii_lowercase, ascii_uppercase
from unicodedata import normalize

BULLET = 0x17
NONE = 0xFF

_ROMAN = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"),
          (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"),
          (4, "IV"), (1, "I"))
_SMALL = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
          "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
          "eighteen", "nineteen")
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_ORDINAL = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
            "nine": "ninth", "twelve": "twelfth"}
_KOREAN_ONES = ("", "하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉")
_KOREAN_TENS = ("", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔")
_RUSSIAN = "абвгдежзиклмнопрстуфхцчшщыэюя"
_HEBREW = "אבגדהוזחטיכלמנסעפצקרשת"
_REPEAT = {
    3: ascii_uppercase, 4: ascii_lowercase, 9: "*†‡§",
    46: "أبتثجحخدذرزسشصضطظعغفقكلمنهوي",
    47: _HEBREW,
    48: "أبجدهوزحطيكلمنسعفصقرشتثخذضغظ",
    49: "".join(map(chr, range(0x915, 0x93A))),
    50: (*map(chr, range(0x905, 0x915)), "अं", "अः"),
    53: "กขคงจฉชซฌญฎฏฐฑฒณดตถทธนบปผฝพฟภมยรลวศษสหฬอฮ",
    58: _RUSSIAN, 59: _RUSSIAN.upper(),
}
_KANA = "ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜｦﾝ"
_IROHA = "ｲﾛﾊﾆﾎﾍﾄﾁﾘﾇﾙｦﾜｶﾖﾀﾚｿﾂﾈﾅﾗﾑｳヰﾉｵｸﾔﾏｹﾌｺｴﾃｱｻｷﾕﾒﾐｼヱﾋﾓｾｽﾝ"
_CYCLE = {12: _KANA, 13: _IROHA, 20: normalize("NFKC", _KANA), 21: normalize("NFKC", _IROHA),
          24: "가나다라마바사아자차카타파하", 25: "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ"}
_ENCLOSED = {18: ("①", 20), 26: ("⒈", 20), 27: ("⑴", 20), 28: ("①", 10), 29: ("㈠", 10)}
_STEMS = "甲乙丙丁戊己庚辛壬癸"
_BRANCHES = "子丑寅卯辰巳午未申酉戌亥"
_DIGITS = "〇一二三四五六七八九"
_FULL = "０１２３４５６７８９"
_TAIWAN = "○一二三四五六七八九"
_DIGITAL = {10: _DIGITS, 14: _FULL, 17: _DIGITS, 19: _FULL, 36: _TAIWAN, 41: "영일이삼사오육칠팔구",
            44: "零一二三四五六七八九", 51: "०१२३४५६७८९", 54: "๐๑๒๓๔๕๖๗๘๙"}
_COUNTING = {
    11: (_DIGITS, "十百千万"),
    16: ("〇壱弐参四伍六七八九", "拾百阡萬"),
    34: ("零壹貳叁肆伍陸柒捌玖", "拾佰仟萬"),
    35: ("零一二三四五六七八九", "十百千萬"),
    38: ("零壹贰叁肆伍陆柒捌玖", "拾佰仟萬"),
    39: ("零一二三四五六七八九", "十百千万"),
    42: ("영일이삼사오육칠팔구", "십백천만"),
}
SUPPORTED = frozenset((*range(52), 53, 54, 57, 58, 59, NONE))


def _english(number, ordinal):
    for scale, name in ((1000, " thousand"), (100, " hundred")):
        if number >= scale:
            high, low = divmod(number, scale)
            head = _english(high, False) + name
            if low:
                return head + " " + _english(low, ordinal)
            return head + ("th" if ordinal else "")
    if number >= 20:
        high, low = divmod(number, 10)
        head = _TENS[high - 2]
        if low:
            return head + "-" + _english(low, ordinal)
        return head[:-1] + "ieth" if ordinal else head
    word = _SMALL[number]
    return _ORDINAL.get(word, word + "th") if ordinal else word


def _hebrew(number):
    if not 0 < number < 10000:
        return str(number)
    parts = []
    for scale, letters in ((1000, _HEBREW), (100, "קרשתךםןףץ"), (10, _HEBREW[9:]), (1, _HEBREW)):
        if scale == 10 and number in (15, 16):
            parts.append("טו" if number == 15 else "טז")
            break
        digit, number = divmod(number, scale)
        if digit:
            parts.append(letters[digit - 1])
    return "".join(parts)


def _counting(number, kind):
    # Groups of four digits, with a single internal zero for skipped places
    # in Chinese. Japanese and Korean suppress ones before powers of ten.
    if kind == 43:
        if 0 < number < 100:
            return _KOREAN_TENS[number // 10] + _KOREAN_ONES[number % 10]
        kind = 42
    digits, places = _COUNTING[kind]
    if number == 0:
        return digits[0]
    result = ""
    if number >= 100000000:  # Only Japanese legal numbers reach this range.
        high, number = divmod(number, 100000000)
        result = _counting(high, kind) + "億"
    if number >= 10000:
        high, number = divmod(number, 10000)
        result += _counting(high, kind) + places[3]
    zero = False
    for power in range(3, -1, -1):
        digit, number = divmod(number, 10 ** power)
        if not digit:
            zero = bool(result)
            continue
        if zero and (kind in (34, 35, 38) or kind == 39 and not result.endswith("万")):
            result += digits[0]
        omit_one = (kind in (11, 42) and power > 0
                    or kind in (35, 39) and power == 1 and not result)
        if digit != 1 or not omit_one:
            result += digits[digit]
        if power:
            result += places[power - 1]
        zero = False
    return result


def format_number(number: int, kind: int) -> str:
    """Use English for spelled-out numbers. Unimplemented formats fall back to decimal."""
    # MS-OI29500, ST_NumberFormat specifies this display limit for Word.
    if kind in (BULLET, NONE) or number > 217_483_647:
        return ""
    if number < 0 or kind in (0, 15, 40):
        return str(number)
    if kind in (1, 2) and number:
        roman = ""
        for value, symbol in _ROMAN:
            count, number = divmod(number, value)
            roman += symbol * count
        return roman if kind == 1 else roman.lower()
    if kind in _REPEAT and number:
        letters = _REPEAT[kind]
        repeats, index = divmod(number - 1, len(letters))
        if (kind == 9 and number > 116) or repeats >= 4096:
            return ""
        if kind == 47:
            return "\u200f" + letters[index] + "ת" * repeats
        text = letters[index] * (repeats + 1)
        if kind == 46:
            return text + "\u200c"
        if kind == 48:
            return "\u200c" + text
        return text
    if kind == 5:
        suffix = {} if 11 <= number % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}
        return str(number) + suffix.get(number % 10, "th")
    if kind in (6, 7):
        return _english(number, kind == 7).capitalize() if number <= 999999 else ""
    if kind == 8:
        return f"{number:X}" if number <= 65535 else ""
    if kind == 17 and number > 9999 or kind == 43 and number > 9999999:
        return ""
    if kind in (11, 34, 35, 38, 39, 42, 44) and number > 999999:
        return ""
    if kind in (33, 37):
        kind = 39 if 0 < number < 100 else (36 if kind == 33 else 10)
    if kind in _DIGITAL:
        return "".join(_DIGITAL[kind][int(digit)] for digit in str(number))
    if kind in _COUNTING or kind == 43:
        return _counting(number, kind)
    if kind in _CYCLE and number:
        sequence = _CYCLE[kind]
        return sequence[(number - 1) % len(sequence)]
    if kind == 22:
        return f"{number:02d}"
    if kind in _ENCLOSED:
        first, limit = _ENCLOSED[kind]
        if 1 <= number <= limit:
            return chr(ord(first) + number - 1)
    if kind in (30, 31, 32) and number:
        if kind == 32:
            return _STEMS[(number - 1) % 10] + _BRANCHES[(number - 1) % 12]
        symbols = _STEMS if kind == 30 else _BRANCHES
        if number <= len(symbols):
            return symbols[number - 1]
    if kind == 45:
        return _hebrew(number)
    if kind == 57:
        return f"- {number} -"
    return str(number)
