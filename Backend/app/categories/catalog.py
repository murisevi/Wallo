"""The categories of Wallo: what identifies each one, and what the user reads.

``name`` and the type identify a category. The rules, the shop profiles and the table
use them, so they never change: a different one would create another category. To change
what the user reads, change ``label``.

All of this is only about the categories of the system. One that the user created has
its own name and colour, although it is called the same.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import settings


@dataclass(frozen=True, slots=True)
class Entry:
    name: str
    type: str  # "expense" | "income"
    icon: str
    color: str
    description: str
    label: str = ""  # What the user reads, if it is not the name
    # Other words to look for it, also its former names.
    aliases: tuple[str, ...] = ()
    # Its place among the usual ones. None if it is with the rest.
    quick_order: int | None = None
    # A former category: it stays where it is, but nobody chooses it any longer.
    is_former: bool = False
    # Money that is not spent, so it has no budget.
    is_special: bool = False
    # Only the user gives it, because what a shop sells does not tell. At most, Wallo
    # suggests it.
    is_by_hand: bool = False
    # The reason of one purchase, which says nothing about the next one.
    is_one_off: bool = False

    @property
    def display_name(self) -> str:
        if self.name == "Vivienda" and not settings.category_housing_split:
            return self.name
        return self.label or self.name


CATALOG: tuple[Entry, ...] = (
    # ── Expenses ─────────────────────────────────────────────────────────────
    Entry(
        "Alimentación",
        "expense",
        "shopping-cart",
        "#22C55E",
        "Súper, mercado, panadería, frutería y tiendas de comestibles.",
        label="Supermercado y alimentación",
        aliases=("compra", "comida", "súper", "carnicería", "pescadería", "pan"),
        quick_order=1,
    ),
    Entry(
        "Restaurantes y Bares",
        "expense",
        "utensils",
        "#F97316",
        "Cafés, copas, comedor y comida de restaurante, también a domicilio.",
        label="Bares y restaurantes",
        aliases=("cena", "almuerzo", "menú", "desayuno", "cafetería", "delivery"),
        quick_order=2,
    ),
    Entry(
        "Transporte",
        "expense",
        "car",
        "#3B82F6",
        "Tren, bus, taxi, combustible, peajes, aparcamiento y taller.",
        aliases=("metro", "gasolina", "coche", "parking", "autobús", "bici"),
        quick_order=3,
    ),
    Entry(
        "Vivienda",
        "expense",
        "home",
        "#8B5CF6",
        "La casa donde vives: alquiler, residencia, hipoteca y comunidad.",
        label="Alquiler e hipoteca",
        aliases=("piso", "casa", "vivienda", "habitación"),
        quick_order=4,
    ),
    Entry(
        "Ocio",
        "expense",
        "gamepad-2",
        "#EC4899",
        "Entradas, cine, conciertos, juegos, gimnasio y deporte.",
        label="Ocio y deporte",
        aliases=("teatro", "museo", "videojuegos", "fitness", "lotería"),
        quick_order=5,
    ),
    Entry(
        "Suscripciones",
        "expense",
        "repeat",
        "#F59E0B",
        "Cuotas de vídeo, música, aplicaciones, IA y nube.",
        aliases=("software", "streaming", "almacenamiento", "apps", "series"),
        quick_order=6,
    ),
    Entry(
        "Salud",
        "expense",
        "heart-pulse",
        "#EF4444",
        "Consultas, dentista, fisioterapia, óptica y farmacia.",
        label="Salud y farmacia",
        aliases=("médico", "gafas", "lentillas", "psicólogo", "hospital", "clínica"),
        quick_order=7,
    ),
    Entry(
        "Otros gastos",
        "expense",
        "circle-dot",
        "#6B7280",
        "Sabes qué es y no necesitas más detalle.",
        aliases=("impuestos", "multa", "electrónica", "envíos", "tabaco", "varios"),
        quick_order=8,
        is_by_hand=True,
    ),
    Entry(
        "Suministros",
        "expense",
        "zap",
        "#EAB308",
        "Luz, agua, gas, internet y móvil.",
        aliases=("teléfono", "fibra", "electricidad", "calefacción", "factura", "wifi"),
    ),
    Entry(
        "Muebles y hogar",
        "expense",
        "sofa",
        "#B45309",
        "Muebles, menaje, electrodomésticos, bricolaje y arreglos de casa.",
        aliases=("ferretería", "reformas", "decoración", "jardín", "vivienda"),
    ),
    Entry(
        "Cuidado personal",
        "expense",
        "scissors",
        "#DB2777",
        "Peluquería, barbería, perfumería y estética.",
        aliases=("cosmética", "belleza", "maquillaje", "champú", "higiene"),
    ),
    Entry(
        "Ropa",
        "expense",
        "shirt",
        "#A855F7",
        "Prendas, zapatos y complementos.",
        label="Ropa y calzado",
        aliases=("zapatillas", "joyas", "bolso", "moda"),
    ),
    Entry(
        "Viajes",
        "expense",
        "plane",
        "#0284C7",
        "Avión, hotel, agencia y coche de alquiler. El tren va en Transporte.",
        aliases=("vuelo", "vacaciones", "alojamiento", "hostal", "maleta"),
    ),
    Entry(
        "Educación",
        "expense",
        "graduation-cap",
        "#06B6D4",
        "Matrículas, cursos, libros de estudio, papelería y autoescuela.",
        aliases=("universidad", "academia", "colegio", "escuela", "clases"),
    ),
    Entry(
        "Seguros",
        "expense",
        "shield",
        "#64748B",
        "Pólizas de salud, coche, hogar o vida.",
        aliases=("aseguradora", "mutua", "prima"),
    ),
    Entry(
        "Mascotas",
        "expense",
        "dog",
        "#D946EF",
        "Veterinario y tienda de animales.",
        aliases=("perro", "gato", "pienso"),
    ),
    Entry(
        "Regalos",
        "expense",
        "gift",
        "#F43F5E",
        "Lo que compras para otra persona.",
        aliases=("flores", "cumpleaños", "boda", "detalle"),
        is_by_hand=True,
        is_one_off=True,
    ),
    Entry(
        "Pagos a personas",
        "expense",
        "users",
        "#0891B2",
        "Envíos a alguien cuando no sabes para qué fueron.",
        aliases=("bizum", "amigos", "transferencia"),
    ),
    Entry(
        "Comisiones bancarias",
        "expense",
        "landmark",
        "#475569",
        "Lo que cobra el banco, también la cuota de la cuenta o la tarjeta.",
        aliases=("mantenimiento", "banco", "cambio de divisa"),
    ),
    Entry(
        "Efectivo retirado",
        "expense",
        "wallet",
        "#4D7C0F",
        "Dinero sacado del cajero.",
        aliases=("retirada", "metálico", "cash"),
    ),
    Entry(
        "Inversión",
        "expense",
        "trending-up",
        "#0F766E",
        "Dinero que pones a invertir. No cuenta como gasto.",
        aliases=("bróker", "fondos", "acciones"),
        is_special=True,
    ),
    Entry(
        "Ocio y Cenas",
        "expense",
        "utensils",
        "#E74C3C",
        "Categoría antigua.",
        is_former=True,
    ),
    Entry(
        "Hogar y Servicios",
        "expense",
        "home",
        "#6B7280",
        "Categoría antigua.",
        is_former=True,
    ),
    # ── Income ───────────────────────────────────────────────────────────────
    Entry(
        "Nómina",
        "income",
        "banknote",
        "#10B981",
        "Lo que te paga tu empresa, también las pagas extra.",
        label="Sueldo",
        aliases=("salario", "nómina", "trabajo"),
        quick_order=1,
    ),
    Entry(
        "Freelance",
        "income",
        "laptop",
        "#14B8A6",
        "Lo que te pagan tus clientes.",
        label="Trabajo por cuenta propia",
        aliases=("autónomo", "freelance", "factura"),
        quick_order=2,
    ),
    Entry(
        "Transferencias recibidas",
        "income",
        "arrow-down-left",
        "#0EA5E9",
        "Dinero que te envían cuando no sabes por qué.",
        aliases=("bizum", "amigos", "familia"),
        quick_order=3,
    ),
    Entry(
        "Otros ingresos",
        "income",
        "plus-circle",
        "#6B7280",
        "Sabes de dónde viene y no necesitas más detalle.",
        aliases=("beca", "ayuda", "intereses", "dividendos", "venta"),
        quick_order=4,
    ),
    Entry(
        "Devoluciones",
        "income",
        "rotate-ccw",
        "#84CC16",
        "Una compra o un cobro que te devuelven.",
        aliases=("reembolso", "abono"),
    ),
    Entry(
        "Retirada de inversión",
        "income",
        "trending-down",
        "#0F766E",
        "Dinero que vuelve de tus inversiones. No cuenta como ingreso.",
        aliases=("bróker", "fondos", "acciones"),
        is_special=True,
    ),
)

_BY_IDENTITY = {(entry.name, entry.type): entry for entry in CATALOG}


def find_entry(name: str, category_type: str, *, is_system: bool) -> Entry | None:
    return _BY_IDENTITY.get((name, category_type)) if is_system else None


# Given to nothing automatically.
BY_HAND: frozenset[str] = frozenset(each.name for each in CATALOG if each.is_by_hand)
NON_SPENDING_CATEGORIES: frozenset[str] = frozenset(
    each.name for each in CATALOG if each.is_special
)
FORMER_CATEGORIES: frozenset[str] = frozenset(
    each.name for each in CATALOG if each.is_former
)
