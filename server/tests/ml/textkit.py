"""Made-up screenshots and documents, whose words are known. Everything in them is invented: names,
numbers and accounts come from a fixed seed. Drawn with libvips (Pango) in whatever fonts there are;
the CI job "ML models" installs free ones first.
"""

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape
from typing import Any

import numpy as np
import pyvips

Colour = tuple[int, int, int]
BLACK, WHITE = (20, 20, 24), (255, 255, 255)
SANS = ("DejaVu Sans", "Liberation Sans", "Noto Sans", "Open Sans", "Roboto")
SERIF = ("Liberation Serif", "DejaVu Serif", "Noto Serif")
MONO = ("DejaVu Sans Mono", "Liberation Mono")

SENTENCES = {
    "en": """The meeting has been moved to Thursday afternoon because the large room is taken.
Please bring your passport and the printed confirmation with you on the first day.
Your order has left our warehouse and should arrive within three working days.
We could not deliver your parcel because nobody answered the door this morning.
Tomorrow it will be mostly cloudy with a little rain towards the evening.
Do not forget to water the plants and to feed the neighbours' cat while we are away.
The museum is closed on Mondays and on public holidays throughout the winter.
Add the butter, stir until the sugar has melted and bake for forty minutes.""",
    "de": """Bitte überweisen Sie den Betrag bis zum Ende des Monats auf das unten genannte Konto.
Die Straßenbahn fährt wegen Bauarbeiten bis Freitag nur bis zum Schlossplatz.
Vielen Dank für Ihre schnelle Rückmeldung und die schönen Bilder vom Ausflug.
Der Kindergarten bleibt am kommenden Montag wegen einer Fortbildung geschlossen.
Größere Änderungen müssen spätestens zwei Wochen vorher angekündigt werden.""",
    "fr": """Le train de nuit partira avec un léger retard à cause des travaux près de la frontière.
Merci de votre visite, nous espérons vous revoir très bientôt dans notre hôtel.
La réunion des élèves aura lieu mercredi à côté de la bibliothèque municipale.
Conservez ce reçu, il vous sera demandé en cas d'échange ou de remboursement.""",
    "es": """El próximo año celebraremos la reunión en el jardín pequeño detrás de la estación.
Señores pasajeros, el autobús a Málaga saldrá del andén número siete.
Mañana habrá lluvias débiles y temperaturas suaves en toda la región.""",
    "pl": """Prosimy o odbiór przesyłki w ciągu siedmiu dni od otrzymania wiadomości.
Sklep będzie zamknięty z powodu święta, zapraszamy ponownie w środę rano.
Dziękujemy za zakupy i życzymy miłego dnia całej rodzinie.""",
    "tr": """Lütfen toplantıya gelmeden önce ekteki belgeleri dikkatlice okuyunuz.
Çarşamba günü şehir merkezinde yoğun yağış bekleniyor, geç kalmayınız.""",
}
NAMES = """Anna Berger|Tomás Ortega|Priya Nair|Jürgen Köhler|Maëlle Dubois|Ewa Wójcik|Deniz Yılmaz
Oliver Marsh|Ingrid Sørensen|Marco Bellini|Hannah Weiß|Rohan Mehta""".replace("\n", "|").split("|")
COMPANIES = """Northwind Garden Supplies|Kessler & Söhne GmbH|Atelier Fontaine|Harbour Lane Dental
Bluebird Cycles|Papelería Rosales|Osteria del Ponte|Greenfield Energy""".replace("\n", "|").split(
    "|"
)
GOODS = """Garden hose 25 m|Oak shelf|Espresso beans|Batteries AA|Printer paper|Desk lamp|Olive oil
Brake pads|Wool blanket|Tomatoes|Whole milk|Rye bread|Sparkling water|Shampoo|Tea towels
Screwdriver set|Light bulb E27|Notebook A5|Rice 1 kg|Oranges""".replace("\n", "|").split("|")


@dataclass
class Page:
    name: str
    image: Any  # a pyvips.Image, RGB
    lines: list[str]  # what is written on it


@dataclass
class Sheet:
    """A background, and text on it."""

    width: int
    height: int
    paper: Colour = WHITE
    lines: list[str] = field(default_factory=list[str])

    def __post_init__(self) -> None:
        self.pixels = np.full((self.height, self.width, 3), self.paper, np.uint8)

    def box(self, x: float, y: float, width: float, height: float, colour: Colour) -> None:
        self.pixels[round(y) : round(y + height), round(x) : round(x + width)] = colour

    def write(
        self,
        text: str,
        x: float,
        y: float,
        size: float,
        font: str,
        colour: Colour = BLACK,
        *,
        width: float | None = None,
        right: bool = False,
        bold: bool = False,
    ) -> float:
        """``size``: pixels of a line of letters, as in CSS. Returns where the next can start."""
        more: dict[str, Any] = {"width": round(width)} if width else {}
        ink = pyvips.Image.text(
            escape(text),
            font=f"{font} {'Bold ' if bold else ''}{size:.2f}",
            dpi=72,
            wrap="word",
            **more,
        )
        left, top = max(0, round(x - ink.width if right else x)), round(y)
        here = self.pixels[top : top + ink.height, left : left + ink.width]
        much = ink.numpy()[: here.shape[0], : here.shape[1], None].astype(np.float32) / 255
        here[:] = np.rint(here * (1 - much) + np.array(colour, np.float32) * much)
        self.lines.append(text)
        return y + max(ink.height, size) + 0.45 * size

    def page(self, name: str) -> Page:
        image = pyvips.Image.new_from_array(self.pixels).copy(interpretation="srgb")
        return Page(name, image, self.lines)


def _plain(width: int, height: int, colour: Colour) -> Any:
    image = pyvips.Image.black(max(1, width), max(1, height), bands=3) + list(colour)
    return image.cast("uchar").copy(interpretation="srgb")


def _sentence(rng: random.Random, *languages: str) -> str:
    return rng.choice(SENTENCES[rng.choice(languages or tuple(SENTENCES))].split("\n"))


def _money(rng: random.Random) -> str:
    return f"{rng.randint(2, 1900)}.{rng.randint(0, 99):02d}"


def _account(rng: random.Random) -> str:
    return "XX" + " ".join(f"{rng.randint(0, 9999):04d}" for _ in range(5))


# --- Screenshots --------------------------------------------------------------------------------


def chat(rng: random.Random) -> Page:
    dark = rng.random() < 0.5
    s = Sheet(1170, 2532, (17, 20, 26) if dark else (240, 238, 233))
    ink, font = (WHITE if dark else BLACK), rng.choice(SANS)
    s.write(f"{rng.randint(1, 23)}:{rng.randint(10, 59)}", 90, 50, 44, font, ink)
    y = s.write(rng.choice(NAMES), 250, 150, 50, font, ink, bold=True) + 60
    while y < 2250:
        mine, text = rng.random() < 0.5, _sentence(rng)
        x = 330 if mine else 50
        s.box(x, y, 790, 250, (0, 92, 75) if mine and dark else (32, 44, 51) if dark else WHITE)
        s.write(text, x + 30, y + 25, 46, font, ink, width=730)
        s.write(f"{rng.randint(1, 23)}:{rng.randint(10, 59)}", x + 760, y + 200, 32, font,
                (150, 160, 165) if dark else (110, 115, 120), right=True)  # fmt: skip
        y += 285
    return s.page("chat dark" if dark else "chat")


def bank(rng: random.Random) -> Page:
    s, font = Sheet(1080, 2340, (247, 248, 250)), rng.choice(SANS)
    s.box(0, 0, 1080, 520, (24, 60, 130))
    s.write("Current account", 60, 170, 44, font, (210, 222, 245))
    s.write(f"€ {_money(rng)}", 60, 250, 90, font, WHITE, bold=True)
    s.write(_account(rng), 60, 400, 36, font, (210, 222, 245))
    y = 600.0
    for _ in range(9):
        s.write(rng.choice(COMPANIES + NAMES), 60, y, 42, font, bold=True)
        s.write(f"-{_money(rng)}", 1020, y, 42, font, right=True)
        s.write(f"Reference {rng.randint(100000, 999999)}", 60, y + 62, 34, font, (120, 125, 135))
        y += 180
    return s.page("bank app")


def ticket(rng: random.Random) -> Page:
    s, font = Sheet(1290, 2796, (232, 90, 60)), rng.choice(SANS)
    s.box(60, 300, 1170, 2100, WHITE)
    grey = (120, 120, 125)
    s.write("Boarding pass", 120, 380, 64, font, bold=True)
    for i, (label, value) in enumerate((
        ("Passenger", rng.choice(NAMES)), ("Flight", f"QX {rng.randint(100, 999)}"),
        ("Gate", f"B{rng.randint(10, 60)}"), ("Seat", f"{rng.randint(1, 38)}{rng.choice('ACDF')}"),
        ("Boarding", f"{rng.randint(5, 22)}:{rng.randint(10, 59)}"),
        ("Booking code", "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))),
    )):  # fmt: skip
        s.write(label, 120, 540 + 230 * i, 38, font, grey)
        s.write(value, 120, 600 + 230 * i, 72, font, bold=True)
    s.write(_sentence(rng, "en", "de"), 120, 2080, 38, font, grey, width=1050)
    return s.page("boarding pass")


def article(rng: random.Random, width: int = 1920, height: int = 1080, scale: float = 1) -> Page:
    s, font = Sheet(width, height), rng.choice(SANS + SERIF)
    s.box(0, 0, width, 90 * scale, (222, 225, 230))
    s.write("news.example/articles/" + str(rng.randint(1000, 99999)), 220 * scale, 48 * scale,
            15 * scale, "DejaVu Sans", (60, 64, 70))  # fmt: skip
    left, column = width * 0.2, width * 0.55
    y = s.write(_sentence(rng), left, 140 * scale, 34 * scale, font, width=column, bold=True)
    y = s.write(f"By {rng.choice(NAMES)}", left, y + 8, 14 * scale, font, (110, 110, 118)) + 14
    while y < height - 110 * scale:
        text = " ".join(_sentence(rng) for _ in range(3))
        y = s.write(text, left, y, 17 * scale, font, width=column) + 12 * scale
    return s.page(f"article {width}x{height}")


def table(rng: random.Random, width: int = 2560, height: int = 1440, size: float = 16) -> Page:
    s, font = Sheet(width, height), rng.choice(SANS)
    s.box(0, 0, width, size * 6, (33, 115, 70))
    y, columns = size * 7, (0.02, 0.2, 0.36, 0.5, 0.6, 0.72, 0.86)
    for at, title in zip(
        columns,
        ("Customer", "Item", "Order number", "Quantity", "Price", "Delivery", "City"),
        strict=True,
    ):
        s.write(title, at * width, y, size, font, bold=True)
    while (y := y + 2.1 * size) < height - 3 * size:
        row = (
            rng.choice(NAMES), rng.choice(GOODS), str(rng.randint(10**6, 10**7)),
            str(rng.randint(1, 40)), _money(rng),
            f"2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
            rng.choice(("Zürich", "Málaga", "Kraków", "Lyon", "Århus", "Leeds", "Bergen", "İzmir")),
        )  # fmt: skip
        for at, cell in zip(columns, row, strict=True):
            s.write(cell, at * width, y, size, font)
    return s.page(f"table {width}x{height}")


def code(rng: random.Random) -> Page:
    s, font = Sheet(1920, 1200, (30, 31, 38)), rng.choice(MONO)
    y, colours = 40.0, ((220, 220, 225), (150, 200, 140), (130, 170, 240), (225, 165, 110))
    nouns = ["invoice", "customer", "payment", "parcel", "window", "album", "report", "ticket"]
    while y < 1130:
        a, b, c = rng.sample(nouns, 3)
        text = rng.choice((
            f"def update_{a}({b}, {c}):", f"    {a} = load({b}, limit={rng.randint(10, 999)})",
            f"    # the {a} may be missing when the {b} is new",
            f"    return {c}.total + {b}.count",
            f'    print("{a} {b} saved")',
        ))  # fmt: skip
        s.write(
            text.strip(),
            90 + 34 * (len(text) - len(text.lstrip())) / 4,
            y,
            20,
            font,
            rng.choice(colours),
        )
        y += 34
    return s.page("code dark")


# --- Paper --------------------------------------------------------------------------------------


def invoice(rng: random.Random) -> Page:
    """A4 at 300 dots per inch: 10 points are 42 pixels."""
    s, font = Sheet(2480, 3508), rng.choice(SANS + SERIF)
    s.write(rng.choice(COMPANIES), 250, 230, 80, font, (30, 60, 110), bold=True)
    s.write(
        f"Harbour Road {rng.randint(1, 200)}, {rng.randint(10000, 99999)} Newport",
        250,
        350,
        38,
        font,
    )
    title = rng.choice(("Invoice", "Rechnung", "Facture"))
    s.write(f"{title} {rng.randint(1000, 99999)}", 250, 700, 64, font, bold=True)
    s.write(
        f"Date {rng.randint(1, 28):02d}.{rng.randint(1, 12):02d}.2026",
        2230,
        720,
        42,
        font,
        right=True,
    )
    s.write(rng.choice(NAMES), 250, 850, 42, font)
    y = s.write(_sentence(rng, "en", "de", "fr"), 250, 1000, 42, font, width=1980) + 60
    s.box(250, y, 1980, 5, BLACK)
    for _ in range(rng.randint(8, 14)):
        y += 85
        s.write(rng.choice(GOODS), 250, y, 42, font)
        s.write(str(rng.randint(1, 20)), 1500, y, 42, font, right=True)
        s.write(_money(rng), 2230, y, 42, font, right=True)
    s.box(250, y + 80, 1980, 5, BLACK)
    s.write("Total", 250, y + 120, 48, font, bold=True)
    s.write(f"{_money(rng)} EUR", 2230, y + 120, 48, font, right=True, bold=True)
    s.write(f"Account {_account(rng)}", 250, 3150, 33, font)
    s.write(_sentence(rng, "en", "de"), 250, 3230, 33, font, width=1980)
    return s.page("invoice")


def letter(rng: random.Random) -> Page:
    s, font = Sheet(2480, 3508, (252, 251, 246)), rng.choice(SERIF)
    s.write(rng.choice(NAMES), 300, 300, 46, font)
    s.write(f"{rng.randint(1, 28)} March 2026", 2180, 300, 46, font, right=True)
    y = 800.0
    language = rng.choice(tuple(SENTENCES))
    while y < 2900:
        text = " ".join(_sentence(rng, language) for _ in range(4))
        y = s.write(text, 300, y, 46, font, width=1880) + 60
    s.write(rng.choice(NAMES), 300, 3150, 46, font)
    return s.page(f"letter {language}")


def receipt(rng: random.Random) -> Page:
    s, font = Sheet(900, 2300, (250, 249, 247)), rng.choice(MONO)
    s.write(rng.choice(COMPANIES).upper(), 60, 80, 44, font, bold=True, width=780)
    s.write(f"Receipt {rng.randint(1000, 9999)}", 60, 240, 34, font)
    y = 340.0
    for _ in range(rng.randint(12, 24)):
        s.write(rng.choice(GOODS), 60, y, 34, font)
        s.write(_money(rng), 840, y, 34, font, right=True)
        y += 62
    s.write("TOTAL", 60, y + 40, 48, font, bold=True)
    s.write(_money(rng), 840, y + 40, 48, font, right=True, bold=True)
    s.write(_sentence(rng, "en", "fr", "es"), 60, y + 160, 32, font, width=780)
    return s.page("receipt")


def photographed(rng: random.Random, page: Page) -> Page:
    """As if it lay on a table: at an angle, not evenly lit, a little out of focus, with noise."""
    width, height = (4032, 3024) if rng.random() < 0.3 else (3024, 4032)
    image = page.image
    scale = 0.86 * min(width / image.width, height / image.height)
    turn = math.radians(rng.uniform(-7, 7))
    lean, shrink = rng.uniform(-0.05, 0.05), rng.uniform(0.9, 1.0)
    a, b = scale * math.cos(turn), -scale * math.sin(turn) + scale * lean
    c, d = scale * math.sin(turn), scale * math.cos(turn) * shrink
    middle = image.width / 2, image.height / 2
    image = image.bandjoin(255).affine(
        [a, b, c, d],
        interpolate=pyvips.Interpolate.new("bicubic"),
        oarea=[0, 0, width, height],
        odx=width / 2 - a * middle[0] - b * middle[1],
        ody=height / 2 - c * middle[0] - d * middle[1],
        background=[0, 0, 0, 0],
    )
    table = _plain(width, height, rng.choice(((112, 78, 52), (60, 66, 72), (170, 160, 148))))
    image = table.composite2(image.copy(interpretation="srgb"), "over").flatten()
    across = pyvips.Image.xyz(width, height)
    light = (
        1
        - rng.uniform(0.15, 0.45) * (across[0] / width)
        - rng.uniform(0, 0.2) * (across[1] / height)
    )
    image = (image * light).gaussblur(rng.uniform(0.6, 1.6))
    image = image + pyvips.Image.gaussnoise(width, height, mean=0, sigma=rng.uniform(3, 9))
    return Page(f"{page.name}, photographed", image.cast("uchar").copy_memory(), page.lines)


def fifty(seed: int = 4711) -> list[Page]:
    rng = random.Random(seed)
    kinds: list[tuple[int, Callable[[random.Random], Page]]] = [
        (6, chat), (3, bank), (3, ticket), (4, article), (2, table), (3, code),
        (2, lambda r: article(r, 3840, 2160, 1)),  # a large screen without enlargement
        (2, lambda r: article(r, 3840, 2160, 2)),
        (1, lambda r: table(r, 3840, 2160, 16)),
        (4, invoice), (4, letter), (3, receipt),
        (5, lambda r: photographed(r, invoice(r))),
        (4, lambda r: photographed(r, letter(r))),
        (4, lambda r: photographed(r, receipt(r))),
    ]  # fmt: skip
    return [make(rng) for count, make in kinds for _ in range(count)]
