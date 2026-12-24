"""Vocabulary for the synthetic supplier sheets. All brands and products are fictional.

num(english, spanish, unit, low, high, step, other labels...)
opt(english, spanish, [(english value, spanish value), ...], other labels...)
Other labels starting with "es:" are used in Spanish sheets, the rest in English ones.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SpecKind:
    en: str
    es: str
    labels_en: tuple[str, ...]
    labels_es: tuple[str, ...]
    unit: str = ""
    low: float = 0
    high: float = 0
    step: float = 1
    options: tuple[tuple[str, str], ...] = ()


def _labels(en: str, es: str, other: tuple[str, ...]) -> dict:
    return {
        "labels_en": (en, *(o for o in other if not o.startswith("es:"))),
        "labels_es": (es, *(o[3:] for o in other if o.startswith("es:"))),
    }


def num(en: str, es: str, unit: str, low: float, high: float, step: float, *other: str) -> SpecKind:
    return SpecKind(en, es, unit=unit, low=low, high=high, step=step, **_labels(en, es, other))


def opt(en: str, es: str, options: list[tuple[str, str]], *other: str) -> SpecKind:
    return SpecKind(en, es, options=tuple(options), **_labels(en, es, other))


# How each unit is written in sheets. The first one is the expected answer.
UNIT_EN = {
    "h": ("h", "hrs", "hours"),
    "min": ("min", "mins", "minutes"),
    "s": ("s", "sec"),
    "months": ("months", "mo", "month"),
    "kg": ("kg", "kgs", "Kg"),
    "g": ("g", "gr", "grams"),
    "W": ("W", "watts"),
    "dB": ("dB", "dBA"),
    "in": ("in", "inch", '"'),
    "L": ("L", "lt", "liters"),
    "rpm": ("rpm", "RPM"),
    "J": ("J", "joules"),
    "L/min": ("L/min", "LPM"),
    "mL/h": ("mL/h", "ml/hr"),
}
UNIT_ES = UNIT_EN | {
    "h": ("h", "hrs", "horas"),
    "min": ("min", "minutos"),
    "s": ("s", "seg"),
    "months": ("meses", "mes"),
    "g": ("g", "gr", "gramos"),
    "W": ("W", "vatios"),
    "in": ("in", "pulg", '"'),
    "L": ("L", "lt", "litros"),
    "J": ("J", "julios"),
}

BATTERY = num("Battery", "Batería", "h", 1, 12, 0.5, "Batt.", "Battery life", "es:Bat.", "es:Autonomía")
WEIGHT = num("Weight", "Peso", "kg", 1.2, 38, 0.1, "Wt", "Net weight", "es:Peso neto")
HEAVY = num("Weight", "Peso", "kg", 45, 480, 5, "Wt", "Net weight", "es:Peso neto")
LIGHT = num("Weight", "Peso", "g", 40, 900, 10, "Wt", "es:Peso neto")
WARRANTY = num("Warranty", "Garantía", "months", 12, 60, 12, "Warr.", "es:Gtía")
POWER = num("Power", "Potencia", "W", 40, 1800, 10, "Pwr", "Power draw", "es:Consumo")
NOISE = num("Noise", "Ruido", "dB", 30, 68, 1, "Noise level", "es:Nivel de ruido")
DISPLAY = num("Display", "Pantalla", "in", 3.5, 21.5, 0.5, "Screen", "es:Pant.")
STORAGE = num("Storage", "Almacenamiento", "GB", 8, 512, 8, "Memory", "es:Memoria")
LOAD = num(
    "Safe working load", "Carga de trabajo segura", "kg", 150, 350, 10, "SWL", "Max load", "es:Carga máx."
)
WIFI = opt(
    "Connectivity",
    "Conectividad",
    [("Wi-Fi", "Wi-Fi"), ("USB", "USB"), ("Ethernet", "Ethernet"), ("Bluetooth", "Bluetooth")],
    "Connection",
    "es:Conexión",
)


@dataclass(frozen=True)
class Kind:
    category: str | None
    nouns_en: tuple[str, ...]
    nouns_es: tuple[str, ...]
    summaries: tuple[tuple[str, str], ...]
    specs: tuple[SpecKind, ...]


KINDS: tuple[Kind, ...] = (
    Kind(
        "ultrasound",
        ("ultrasound", "ultrasound system", "portbl ultrasound"),
        ("ultrasonido", "ecógrafo", "ultrason. portátil"),
        (
            ("Portable ultrasound for bedside exams.", "Ultrasonido portátil para exámenes a pie de cama."),
            ("General imaging ultrasound for clinics.", "Ultrasonido de imagen general para clínicas."),
        ),
        (
            BATTERY,
            WEIGHT,
            DISPLAY,
            STORAGE,
            WARRANTY,
            num("Probe ports", "Puertos de sonda", "", 1, 5, 1, "Transducer ports", "es:Puertos p/sonda"),
        ),
    ),
    Kind(
        "patient monitor",
        ("patient monitor", "bedside monitor", "pt. monitor"),
        ("monitor de paciente", "monitor de signos vitales", "mon. de paciente"),
        (
            ("Bedside monitor for general wards.", "Monitor de cabecera para hospitalización general."),
            ("Compact monitor for transport and recovery.", "Monitor compacto para traslado y recuperación."),
        ),
        (
            BATTERY,
            WEIGHT,
            DISPLAY,
            WARRANTY,
            WIFI,
            num("Trend memory", "Memoria de tendencias", "h", 24, 240, 24, "Trends", "es:Tendencias"),
        ),
    ),
    Kind(
        "pulse oximeter",
        ("pulse oximeter", "fingertip oximeter", "SpO2 oximeter"),
        ("oxímetro de pulso", "pulsioxímetro", "oxímetro"),
        (
            ("Pulse oximeter for spot checks.", "Oxímetro de pulso para mediciones puntuales."),
            ("Handheld oximeter with alarms.", "Oxímetro de mano con alarmas."),
        ),
        (
            BATTERY,
            LIGHT,
            WARRANTY,
            DISPLAY,
            num("Accuracy", "Exactitud", "%", 1, 3, 1, "Acc.", "es:Precisión"),
        ),
    ),
    Kind(
        "infusion pump",
        ("infusion pump", "volumetric pump", "infus. pump"),
        ("bomba de infusión", "bomba volumétrica", "bomba infus."),
        (
            ("Volumetric pump for hospital wards.", "Bomba volumétrica para áreas de hospitalización."),
            ("Infusion pump with drug library.", "Bomba de infusión con biblioteca de fármacos."),
        ),
        (
            BATTERY,
            WEIGHT,
            WARRANTY,
            POWER,
            num("Max flow rate", "Flujo máximo", "mL/h", 600, 1500, 100, "Flow rate max", "es:Flujo máx."),
        ),
    ),
    Kind(
        "syringe pump",
        ("syringe pump", "syringe driver", "syr. pump"),
        ("bomba de jeringa", "perfusor de jeringa", "bomba jeringa"),
        (
            ("Syringe pump for intensive care.", "Bomba de jeringa para cuidados intensivos."),
            ("Stackable syringe pump.", "Bomba de jeringa apilable."),
        ),
        (
            BATTERY,
            WEIGHT,
            WARRANTY,
            NOISE,
            num("Max syringe size", "Jeringa máxima", "mL", 20, 60, 10, "Syringe max", "es:Jeringa máx."),
        ),
    ),
    Kind(
        "defibrillator",
        ("defibrillator", "AED", "defib."),
        ("desfibrilador", "DEA", "desfib."),
        (
            ("Defibrillator with voice guidance.", "Desfibrilador con guía de voz."),
            ("Defibrillator for ambulances and clinics.", "Desfibrilador para ambulancias y clínicas."),
        ),
        (
            WEIGHT,
            WARRANTY,
            DISPLAY,
            num("Max energy", "Energía máxima", "J", 150, 360, 10, "Energy max", "es:Energía máx."),
            num("Charge time", "Tiempo de carga", "s", 4, 12, 1, "Charging time", "es:T. de carga"),
        ),
    ),
    Kind(
        "ecg",
        ("ECG", "electrocardiograph", "EKG machine"),
        ("electrocardiógrafo", "ECG", "electrocardiog."),
        (
            ("Compact ECG for clinics.", "ECG compacto para clínicas."),
            ("ECG with automatic interpretation.", "ECG con interpretación automática."),
        ),
        (
            BATTERY,
            WEIGHT,
            DISPLAY,
            STORAGE,
            WARRANTY,
            opt("Leads", "Derivaciones", [("3", "3"), ("6", "6"), ("12", "12")], "ECG leads", "es:Deriv."),
        ),
    ),
    Kind(
        "spirometer",
        ("spirometer", "PC spirometer", "spirom."),
        ("espirómetro", "espirómetro para PC", "espirom."),
        (
            ("Spirometer for lung function tests.", "Espirómetro para pruebas de función pulmonar."),
            ("Portable spirometer for clinics.", "Espirómetro portátil para consultorios."),
        ),
        (
            BATTERY,
            LIGHT,
            WARRANTY,
            WIFI,
            num("Max volume", "Volumen máximo", "L", 8, 14, 1, "Volume max", "es:Volumen máx."),
        ),
    ),
    Kind(
        "ventilator",
        ("ventilator", "ICU ventilator", "transport ventilator"),
        ("ventilador", "ventilador mecánico", "ventilador de traslado"),
        (
            (
                "Ventilator with invasive and non-invasive modes.",
                "Ventilador con modos invasivo y no invasivo.",
            ),
            ("Ventilator for patient transport.", "Ventilador para traslado de pacientes."),
        ),
        (
            BATTERY,
            WEIGHT,
            DISPLAY,
            NOISE,
            WARRANTY,
            num("Max flow", "Flujo máximo", "L/min", 120, 260, 10, "Peak flow", "es:Flujo pico"),
        ),
    ),
    Kind(
        "x-ray",
        ("mobile X-ray", "digital X-ray", "X-ray unit"),
        ("rayos X móvil", "equipo de rayos X", "rayos X digital"),
        (
            ("Mobile X-ray for wards.", "Equipo de rayos X móvil para hospitalización."),
            ("Digital X-ray with wireless detector.", "Rayos X digital con detector inalámbrico."),
        ),
        (
            HEAVY,
            WARRANTY,
            STORAGE,
            DISPLAY,
            num("Max voltage", "Voltaje máximo", "kV", 100, 150, 5, "Tube voltage max", "es:Voltaje máx."),
        ),
    ),
    Kind(
        "sterilizer",
        ("autoclave", "steam sterilizer", "tabletop autoclave"),
        ("autoclave", "esterilizador de vapor", "esteriliz."),
        (
            ("Steam sterilizer for clinics.", "Esterilizador de vapor para clínicas."),
            ("Autoclave with automatic drying.", "Autoclave con secado automático."),
        ),
        (
            HEAVY,
            POWER,
            WARRANTY,
            NOISE,
            num("Chamber", "Cámara", "L", 12, 90, 1, "Chamber volume", "es:Vol. de cámara"),
            num("Cycle time", "Tiempo de ciclo", "min", 12, 60, 1, "Cycle", "es:Ciclo"),
        ),
    ),
    Kind(
        "hospital bed",
        ("hospital bed", "electric bed", "hosp. bed"),
        ("cama hospitalaria", "cama eléctrica", "cama hosp."),
        (
            ("Electric bed with side rails.", "Cama eléctrica con barandales."),
            ("Adjustable bed for general wards.", "Cama ajustable para hospitalización general."),
        ),
        (
            HEAVY,
            LOAD,
            WARRANTY,
            num("Functions", "Funciones", "", 2, 7, 1, "No. of functions", "es:No. de funciones"),
            opt(
                "Mattress",
                "Colchón",
                [("foam", "espuma"), ("air", "aire")],
                "Mattress type",
                "es:Tipo de colchón",
            ),
        ),
    ),
    Kind(
        "stretcher",
        ("stretcher", "transport stretcher", "patient trolley"),
        ("camilla", "camilla de traslado", "camilla transp."),
        (
            ("Stretcher for emergency rooms.", "Camilla para urgencias."),
            ("Hydraulic stretcher for transport.", "Camilla hidráulica para traslado."),
        ),
        (
            HEAVY,
            LOAD,
            WARRANTY,
            num("Wheel size", "Tamaño de rueda", "mm", 125, 200, 25, "Wheels", "es:Ruedas"),
            opt(
                "Frame",
                "Estructura",
                [("steel", "acero"), ("aluminum", "aluminio")],
                "Frame material",
                "es:Marco",
            ),
        ),
    ),
    Kind(
        "surgical light",
        ("surgical light", "operating light", "surg. light"),
        ("lámpara quirúrgica", "lámpara de quirófano", "lámp. quirúrgica"),
        (
            ("LED light for operating rooms.", "Lámpara LED para quirófanos."),
            ("Ceiling light for minor surgery.", "Lámpara de techo para cirugía menor."),
        ),
        (
            POWER,
            WARRANTY,
            HEAVY,
            num("Illuminance", "Iluminancia", "lux", 40000, 160000, 10000, "Light output", "es:Iluminación"),
            opt("Mounting", "Montaje", [("ceiling", "techo"), ("wall", "pared")], "Mount", "es:Instalación"),
        ),
    ),
    Kind(
        "suction unit",
        ("suction unit", "surgical aspirator", "suction pump"),
        ("aspirador quirúrgico", "unidad de succión", "aspirador"),
        (
            ("Portable suction for clinics.", "Aspirador portátil para clínicas."),
            ("Suction unit for minor surgery.", "Unidad de succión para cirugía menor."),
        ),
        (
            BATTERY,
            WEIGHT,
            NOISE,
            WARRANTY,
            num("Max vacuum", "Vacío máximo", "mmHg", 300, 680, 20, "Vacuum max", "es:Vacío máx."),
            num("Jar volume", "Volumen del frasco", "L", 1, 5, 1, "Jar", "es:Frasco"),
        ),
    ),
    Kind(
        "centrifuge",
        ("centrifuge", "lab centrifuge", "benchtop centrif."),
        ("centrífuga", "centrífuga de laboratorio", "centríf. de mesa"),
        (
            ("Benchtop centrifuge for clinical labs.", "Centrífuga de mesa para laboratorio clínico."),
            ("Quiet centrifuge for small labs.", "Centrífuga silenciosa para laboratorios pequeños."),
        ),
        (
            WEIGHT,
            POWER,
            NOISE,
            WARRANTY,
            num("Max speed", "Velocidad máxima", "rpm", 3000, 15000, 500, "Speed max", "es:Vel. máx."),
            num("Tubes", "Tubos", "", 6, 48, 2, "Tube capacity", "es:Capacidad de tubos"),
        ),
    ),
    Kind(
        "microscope",
        ("microscope", "lab microscope", "binocular microscope"),
        ("microscopio", "microscopio de laboratorio", "microscopio binocular"),
        (
            ("Microscope for teaching and routine work.", "Microscopio para enseñanza y rutina."),
            ("LED microscope for clinical labs.", "Microscopio LED para laboratorio clínico."),
        ),
        (
            WEIGHT,
            WARRANTY,
            POWER,
            num("Objectives", "Objetivos", "", 3, 5, 1, "No. of objectives", "es:No. de objetivos"),
            opt(
                "Light source", "Iluminación", [("LED", "LED"), ("halogen", "halógena")], "Lamp", "es:Lámpara"
            ),
        ),
    ),
    Kind(
        "examination table",
        ("examination table", "exam table", "exam couch"),
        ("mesa de exploración", "mesa de examen", "mesa de explor."),
        (
            ("Examination table with adjustable backrest.", "Mesa de exploración con respaldo ajustable."),
            ("Electric exam table for clinics.", "Mesa de exploración eléctrica para clínicas."),
        ),
        (
            HEAVY,
            LOAD,
            WARRANTY,
            num("Width", "Ancho", "cm", 55, 80, 1, "Table width", "es:Ancho de mesa"),
            num("Sections", "Secciones", "", 2, 4, 1, "No. of sections", "es:No. de secciones"),
        ),
    ),
    Kind(
        "oxygen concentrator",
        ("oxygen concentrator", "O2 concentrator", "oxygen conc."),
        ("concentrador de oxígeno", "concentrador de O2", "concentr. de oxígeno"),
        (
            (
                "Stationary oxygen concentrator for home use.",
                "Concentrador de oxígeno fijo para uso en casa.",
            ),
            ("Oxygen concentrator with purity alarm.", "Concentrador de oxígeno con alarma de pureza."),
        ),
        (
            WEIGHT,
            POWER,
            NOISE,
            WARRANTY,
            num("Max flow", "Flujo máximo", "L/min", 3, 10, 1, "Flow max", "es:Flujo máx."),
            num("Purity", "Pureza", "%", 90, 96, 1, "O2 purity", "es:Pureza de O2"),
        ),
    ),
    Kind(
        "nebulizer",
        ("nebulizer", "compressor nebulizer", "nebuliz."),
        ("nebulizador", "nebulizador de compresor", "nebuliz."),
        (
            ("Compressor nebulizer for daily use.", "Nebulizador de compresor para uso diario."),
            ("Portable mesh nebulizer.", "Nebulizador de malla portátil."),
        ),
        (
            BATTERY,
            LIGHT,
            NOISE,
            WARRANTY,
            POWER,
            num("Particle size", "Tamaño de partícula", "um", 1.5, 5, 0.5, "MMAD", "es:Partícula"),
        ),
    ),
    # Real sheets also bring products the catalog has no category for.
    Kind(
        None,
        ("infant scale", "baby scale"),
        ("báscula para bebés", "báscula pediátrica"),
        (("Digital scale for newborns.", "Báscula digital para recién nacidos."),),
        (WEIGHT, WARRANTY, DISPLAY, LOAD),
    ),
    Kind(
        None,
        ("video laryngoscope", "laryngoscope"),
        ("videolaringoscopio", "laringoscopio"),
        (("Laryngoscope with recording.", "Laringoscopio con grabación."),),
        (BATTERY, LIGHT, DISPLAY, STORAGE, WARRANTY),
    ),
)

# Name parts are split between train and test, so test names are never seen in training.
BRANDS = {
    "train": (
        "Arvelto Medica",
        "Belmarix",
        "Corvanta Devices",
        "Drelvik Instruments",
        "Eltoramed Works",
        "Fennorix",
        "Galdrim Biomedica",
        "Hestovar",
        "Ivernal Systems",
        "Jorvanta Salud",
        "Kremlow Labs",
        "Lurenda Clinica",
        "Mavrosil",
        "Nerquist Devices",
        "Ombrista Medical",
        "Palderon",
    ),
    "test": (
        "Quorvane Medical",
        "Rostelva",
        "Sundrako Instruments",
        "Tavermil Salud",
        "Ulvestra",
        "Vondarim Devices",
        "Wexlora Labs",
        "Yarvento Clinica",
    ),
}
STEMS = {
    "train": (
        "Alto",
        "Brivo",
        "Cresta",
        "Dorma",
        "Elvo",
        "Fluxa",
        "Grato",
        "Helio",
        "Ixo",
        "Junco",
        "Kelo",
        "Luma",
        "Mirva",
        "Nodo",
        "Orbi",
        "Prado",
    ),
    "test": ("Quilo", "Riva", "Selvo", "Tarna", "Umbra", "Velto", "Wara", "Zenda"),
}
ENDINGS = ("line", "med", "nova", "care", "tec", "vita", "scan", "flow", "go", "pro")
