import random
import urllib.request
from datetime import timedelta, time

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.text import slugify

from core.models import (
    UserProfile, BusinessCategory, OperationType, MembershipPlan,
    Business, BusinessSchedule, ProductCategory, Product,
    Promotion, Order, OrderItem, AdBanner, AnalyticsEvent
)


# Banco de fotografías reales (Unsplash) por categoría para descargar y convertir a WebP
IMAGE_BANK = {
    'cafeteria': [
        'https://images.unsplash.com/photo-1509042239860-f550ce710b93?w=800&q=80',
        'https://images.unsplash.com/photo-1495474472287-4d71bcdd2085?w=800&q=80',
        'https://images.unsplash.com/photo-1554118811-1e0d58224f24?w=800&q=80',
        'https://images.unsplash.com/photo-1578985545062-69928b1d9587?w=800&q=80',
        'https://images.unsplash.com/photo-1555507036-ab1f4038808a?w=800&q=80',
        'https://images.unsplash.com/photo-1511920170033-f8396924c348?w=800&q=80',
    ],
    'restaurante': [
        'https://images.unsplash.com/photo-1568901346375-23c9450c58cd?w=800&q=80',
        'https://images.unsplash.com/photo-1513104890138-7c749659a591?w=800&q=80',
        'https://images.unsplash.com/photo-1544025162-d76694265947?w=800&q=80',
        'https://images.unsplash.com/photo-1579871494447-9811cf80d66c?w=800&q=80',
        'https://images.unsplash.com/photo-1555939594-58d7cb561ad1?w=800&q=80',
        'https://images.unsplash.com/photo-1504674900247-0877df9cc836?w=800&q=80',
    ],
    'food-truck': [
        'https://images.unsplash.com/photo-1565123409695-7b5ef63a2efb?w=800&q=80',
        'https://images.unsplash.com/photo-1619740455993-9e612b1af08a?w=800&q=80',
        'https://images.unsplash.com/photo-1573080496219-bb080dd4f877?w=800&q=80',
        'https://images.unsplash.com/photo-1550547660-d9450f859349?w=800&q=80',
        'https://images.unsplash.com/photo-1565299585323-38d6b0865b47?w=800&q=80',
        'https://images.unsplash.com/photo-1529006557810-274b9b2fc783?w=800&q=80',
    ],
}

# 10 Ciudades de Chile con puntos reales distribuidos en distintos barrios
CITIES_DATA = [
    {
        'city': 'Hualpén',
        'center': (-36.7942, -73.0821),
        'spots': [
            ('Av. Colón 8950', 'A pasos de Municipalidad de Hualpén', -36.79425, -73.08214),
            ('Av. Costanera esq. Arteaga Alemparte', 'Mirador Río Biobío', -36.80182, -73.09541),
            ('Calle Postdam 640', 'Frente a Parque Central', -36.79110, -73.07680),
            ('Calle Bélgica 1420', 'Esquina Av. Grecia', -36.78850, -73.08890),
            ('Av. Gran Bretaña 4310', 'Sector Lan-B', -36.79640, -73.07950),
            ('Av. Golondrinas 1890', 'Sector Peñuelas', -36.78490, -73.09210),
            ('Finlandia 720', 'Población Irene Frei', -36.79230, -73.07240),
            ('Av. Las Golondrinas esq. Potsdam', 'Paradero 4', -36.78710, -73.08120),
            ('Curanilahue 310', 'Sector Floresta 2', -36.79890, -73.08670),
            ('Calle Bremen 515', 'Cerca de CESFAM Hualpén', -36.79020, -73.08460),
        ]
    },
    {
        'city': 'Concepción',
        'center': (-36.8270, -73.0503),
        'spots': [
            ('Barros Arana 845', 'Paseo Peatonal Centro', -36.82690, -73.05020),
            ('Chacabuco 1290', 'Barrio Universitario UdeC', -36.82940, -73.03890),
            ('Av. Paicaví 620', 'Frente a Plaza Perú', -36.82780, -73.04120),
            ('Víctor Lamas 410', 'Frente a Parque Ecuador', -36.83210, -73.05340),
            ('O’Higgins 680', 'A media cuadra de Plaza Independencia', -36.82610, -73.05180),
            ('Aníbal Pinto 530', 'Galería Comercial Centro', -36.82530, -73.04910),
            ('Av. Los Carrera 1450', 'Esquina Ongolmo', -36.82140, -73.04450),
            ('Tucapel 380', 'Sector Tribunales', -36.82820, -73.05290),
            ('Av. Collao 1120', 'Cerca de Universidad del Bío-Bío', -36.82290, -73.01850),
            ('Lincoyán 440', 'Entre Freire y Maipú', -36.82450, -73.05410),
        ]
    },
    {
        'city': 'Talcahuano',
        'center': (-36.7249, -73.1168),
        'spots': [
            ('Av. Blanco Encalada 410', 'Frente a La Poza / Bentoteca', -36.71540, -73.11320),
            ('Av. Colón 3420', 'Sector Las Higueras', -36.74480, -73.10560),
            ('Av. Jorge Alessandri 3177', 'Sector Brisas del Sol', -36.78450, -73.06820),
            ('San Martín 215', 'Centro Cívico Talcahuano', -36.71820, -73.11490),
            ('Av. Desiderio García 780', 'Sector Medio Camino', -36.76210, -73.09140),
            ('Valdivia 390', 'A pasos de Plaza Arturo Prat', -36.71690, -73.11580),
            ('Av. Almirante Latorre 1120', 'Sector Salinas', -36.73510, -73.11120),
            ('Los Araucanos 240', 'Villa Presidente Ríos', -36.73940, -73.10180),
            ('Av. Manuel Rodríguez 560', 'Sector Arenal', -36.72310, -73.11750),
            ('Camino El Morro 180', 'Caleta El Morro', -36.72100, -73.10890),
        ]
    },
    {
        'city': 'San Pedro de la Paz',
        'center': (-36.8427, -73.1031),
        'spots': [
            ('Av. Pedro Aguirre Cerda 1055', 'Sector Huertos Familiares', -36.84320, -73.10450),
            ('Av. Michaihue 420', 'Frente a estación Biotren', -36.85890, -73.12410),
            ('Camino El Venado 890', 'Strip Center Andalúe', -36.85140, -73.08920),
            ('Los Claveles 130', 'Parque Laguna Grande', -36.84710, -73.10180),
            ('Av. Portal San Pedro 5200', 'Acceso Sur', -36.87420, -73.13650),
            ('Diagonal Bío-Bío 210', 'Villa San Pedro', -36.84150, -73.10890),
            ('Av. Las Torres 940', 'Sector Candelaria', -36.85320, -73.11840),
            ('Los Aromos 340', 'Barrio Residencial', -36.84580, -73.10620),
            ('Av. Laguna Chica 710', 'Balneario Municipal', -36.84950, -73.09540),
            ('Daniel Belmar 1650', 'Boca Sur', -36.84820, -73.12980),
        ]
    },
    {
        'city': 'Santiago',
        'center': (-33.4372, -70.6506),
        'spots': [
            ('Av. Providencia 2140', 'Metro Los Leones', -33.42210, -70.60980),
            ('José Victorino Lastarria 288', 'Barrio Lastarria', -33.43790, -70.64120),
            ('Av. Irarrázaval 2450', 'Plaza Ñuñoa', -33.45340, -70.60120),
            ('Pío Nono 190', 'Barrio Bellavista', -33.43350, -70.63510),
            ('Av. Italia 1320', 'Barrio Italia', -33.44680, -70.62540),
            ('Av. Apoquindo 4500', 'Metro Escuela Militar', -33.41420, -70.58410),
            ('Paseo Bulnes 340', 'Santiago Centro', -33.44890, -70.65320),
            ('Av. Manuel Montt 890', 'Providencia', -33.43120, -70.61890),
            ('Av. Pajaritos 2980', 'Plaza de Maipú', -33.51040, -70.75720),
            ('Av. Vicuña Mackenna 6100', 'La Florida', -33.51890, -70.59840),
        ]
    },
    {
        'city': 'Valparaíso',
        'center': (-33.0472, -71.6127),
        'spots': [
            ('Paseo Gervasoni 42', 'Cerro Concepción', -33.04280, -71.62690),
            ('Calle Urriola 510', 'Cerro Alegre', -33.04390, -71.62780),
            ('Av. Argentina 320', 'Frente a Congreso Nacional', -33.04750, -71.60540),
            ('Plaza Aníbal Pinto 1180', 'Plan de Valparaíso', -33.04560, -71.62280),
            ('Av. Pedro Montt 2140', 'Parque Italia', -33.04680, -71.61390),
            ('Calle Almirante Montt 390', 'Subida Cerro Alegre', -33.04510, -71.62520),
            ('Av. Gran Bretaña 640', 'Playa Ancha', -33.03120, -71.63890),
            ('Calle Condell 1450', 'Plaza Victoria', -33.04620, -71.61940),
            ('Av. Errázuriz 1120', 'Frente a Estación Puerto', -33.03980, -71.62810),
            ('Paseo 21 de Mayo 120', 'Mirador Artillería', -33.03390, -71.63150),
        ]
    },
    {
        'city': 'Viña del Mar',
        'center': (-33.0245, -71.5518),
        'spots': [
            ('Av. San Martín 480', 'Entre 5 y 6 Norte', -33.01690, -71.55480),
            ('Av. Libertad 790', 'A pasos de Mall Marina', -33.01240, -71.54920),
            ('Av. Borgoño 14500', 'Sector 5 Reñaca', -32.97210, -71.54480),
            ('Calle Valparaíso 540', 'Centro Viña del Mar', -33.02480, -71.55290),
            ('8 Norte 410', 'Barrio Gastronómico Poniente', -33.01420, -71.55310),
            ('Av. Perú 320', 'Borde Costero', -33.01950, -71.55790),
            ('Álvarez 680', 'Frente a Quinta Vergara', -33.02790, -71.55140),
            ('Av. Concón Reñaca 340', 'Bosques de Montemar', -32.94890, -71.53620),
            ('Quillota 890', 'Sector Hospital Gustavo Fricke', -33.02180, -71.54410),
            ('1 Poniente 240', 'Cerca de Casino Municipal', -33.02090, -71.55560),
        ]
    },
    {
        'city': 'La Serena',
        'center': (-29.9027, -71.2519),
        'spots': [
            ('Av. del Mar 2400', 'Frente a Faro Monumental', -29.90580, -71.27420),
            ('Arturo Prat 460', 'Frente a Plaza de Armas', -29.90290, -71.25210),
            ('Av. Francisco de Aguirre 380', 'Eje Patrimonial', -29.90480, -71.25690),
            ('Av. Balmaceda 1890', 'Sector Paradero 4', -29.91820, -71.24890),
            ('Gregorio Cordovez 520', 'Paseo Peatonal Centro', -29.90350, -71.25040),
            ('Av. Cuatro Esquinas 1120', 'Camino a la Playa', -29.92680, -71.26120),
            ('Av. El Santo 1450', 'Sector Estadio La Portada', -29.90940, -71.24780),
            ('Av. Guillermo Ulriksen 2900', 'San Joaquín', -29.93120, -71.23650),
            ('O’Higgins 610', 'Barrio Histórico', -29.90410, -71.25150),
            ('Av. Pacífico 3100', 'Sector Peñuelas Norte', -29.93890, -71.27240),
        ]
    },
    {
        'city': 'Temuco',
        'center': (-38.7359, -72.5904),
        'spots': [
            ('Av. Alemania 0670', 'Barrio Avenida Alemania', -38.73720, -72.60890),
            ('Arturo Prat 540', 'Plaza Aníbal Pinto', -38.73610, -72.59020),
            ('Manuel Bulnes 420', 'Centro Comercial Temuco', -38.73520, -72.58910),
            ('Av. Pablo Neruda 01890', 'Sector Estadio Germán Becker', -38.74290, -72.61840),
            ('Av. Caupolicán 780', 'Eje Central', -38.73840, -72.59480),
            ('Balmaceda 310', 'Cerca de Feria Pinto', -38.73120, -72.58190),
            ('Av. Javiera Carrera 1240', 'Sector Los Pablos', -38.73280, -72.62510),
            ('Montt 810', 'Paseo Bulnes', -38.73690, -72.59180),
            ('Av. San Martín 0450', 'Barrio Inglés', -38.73980, -72.60540),
            ('Av. Rudecindo Ortega 1900', 'Acceso Norte', -38.71890, -72.57820),
        ]
    },
    {
        'city': 'Puerto Montt',
        'center': (-41.4693, -72.9424),
        'spots': [
            ('Av. Diego Portales 520', 'Costanera Puerto Montt', -41.47180, -72.93980),
            ('Av. Angelmó 1840', 'Caleta y Mercado Angelmó', -41.48210, -72.95890),
            ('Antonio Varas 640', 'Calle Comercial Centro', -41.47040, -72.94120),
            ('Av. Juan Soler Manfredini 120', 'Camino a Pelluco', -41.47690, -72.91840),
            ('Balneario Pelluco 340', 'Costanera Pelluco', -41.48320, -72.90410),
            ('Urmeneta 480', 'Plaza de Armas Puerto Montt', -41.47110, -72.93850),
            ('Av. Presidente Ibáñez 890', 'Sector Terraza', -41.46280, -72.94620),
            ('Av. Austral 1420', 'Sector Valle Volcanes', -41.45490, -72.92180),
            ('Benavente 510', 'Centro Cívico', -41.46980, -72.94010),
            ('Av. Cardonal 2100', 'Sector Mirasol', -41.46850, -72.97420),
        ]
    },
]

# Plantillas de locales gastronómicos (10 variaciones por ciudad)
BUSINESS_TEMPLATES = [
    {
        'prefix': 'Café Origen',
        'cat': 'cafeteria',
        'op': 'fixed',
        'plan': 'pro',
        'badge': 'SERCOTEC',
        'desc': 'Café de especialidad tostado en origen, repostería artesanal en masa madre y desayunos todo el día.',
        'tags': 'café, espresso, cappuccino, latte, torta, medialuna, desayuno, brunch, wifi',
        'menu': {
            'Cafetería de Especialidad': [
                ('Espresso Doble Origen', 'Extracción 60ml grano arábica lavado.', 2400, True, True),
                ('Cappuccino Cremoso', 'Leche texturizada con cacao amargo.', 3100, True, True),
                ('Flat White', 'Doble shot de espresso y microespuma sedosa.', 3300, True, False),
                ('Iced Latte Vainilla', 'Café frío con hielo y syrup natural.', 3600, True, False),
            ],
            'Pastelería Artesanal': [
                ('Croissant de Mantequilla', 'Hojaldre francés horneado cada mañana.', 2600, True, True),
                ('Torta Tres Leches Casera', 'Porción generosa con merengue suizo.', 4200, True, False),
                ('Cheesecake Frutos Rojos', 'Base de galleta crujiente y coulis natural.', 4400, False, False),
            ]
        },
        'promo': ('Hora Valle: Cappuccino + Croissant', 'happy_hour', 5700, 3900)
    },
    {
        'prefix': 'La Ruta del Bajón',
        'cat': 'food-truck',
        'op': 'mobile',
        'plan': 'pro',
        'badge': 'HUALPEN',
        'desc': 'Food Truck gourmet: completos gigantes en pan amasado, churrascos a la plancha y papas rústicas.',
        'tags': 'completo, italiano, churrasco, papas fritas, food truck, carrito, bajon, mayo casera',
        'menu': {
            'Completos y Sándwiches': [
                ('Completo Italiano XL', 'Vienesa artesanal, palta hass, tomate y mayo casera.', 3400, True, True),
                ('Churrasco Italiano Plancha', 'Carne laminada, palta, tomate y mayo en pan frica.', 5200, True, True),
                ('As Luco Especial', 'Carne picada a la plancha con queso fundido.', 5400, True, False),
            ],
            'Papas y Bebidas': [
                ('Papas Bravas con Cheddar y Tocino', 'Porción abundante para compartir.', 4800, True, True),
                ('Bebida Lata 350cc', 'Variedad de sabores bien heladas.', 1500, True, False),
            ]
        },
        'promo': ('Combo Bajón: 2 Completos XL + Bebida', 'daily_deal', 8300, 6500)
    },
    {
        'prefix': 'Trattoria & Pizzas',
        'cat': 'restaurante',
        'op': 'fixed',
        'plan': 'gratis',
        'badge': '',
        'desc': 'Pizzas a la piedra de fermentación lenta (48 hrs) y pastas frescas hechas en casa.',
        'tags': 'pizza, pasta, lasaña, italiana, almuerzo, cena, mozzarella, pepperoni',
        'menu': {
            'Pizzas a la Piedra (32 cm)': [
                ('Pizza Margherita', 'Salsa pomodoro San Marzano, mozzarella y albahaca.', 8900, True, True),
                ('Pizza Pepperoni Crujiente', 'Doble pepperoni, mozzarella y orégano fresco.', 10500, True, True),
                ('Pizza Cuatro Quesos', 'Mozzarella, gorgonzola, parmesano y mantecoso.', 11200, True, False),
            ],
            'Pastas Frescas': [
                ('Lasaña Boloñesa al Horno', 'Carne cocida 4 horas con salsa bechamel.', 8500, True, False),
            ]
        },
        'promo': ('Oferta Mediodía: Pizza Margherita + 2 Bebidas', 'daily_deal', 11900, 9500)
    },
    {
        'prefix': 'Café & Dulcería La Plaza',
        'cat': 'cafeteria',
        'op': 'fixed',
        'plan': 'rescate',
        'badge': '',
        'desc': 'Cafetería de barrio con kuchenes sureños, berlines rellenos y lotes de rescate al cierre.',
        'tags': 'café, kuchen, berlines, dulce, pasteleria, once, rescate, torta',
        'menu': {
            'Cafés y Tés': [
                ('Café Americano Grande', 'Tueste medio equilibrado.', 2200, True, False),
                ('Chocolate Caliente Artesanal', 'Cacao 70% con malvaviscos.', 3400, True, True),
            ],
            'Repostería del Día': [
                ('Kuchen de Nuez y Manjar', 'Receta tradicional del sur.', 3300, True, True),
                ('Pack 3 Berlines Crema', 'Recién espolvoreados con azúcar flor.', 3200, True, False),
            ]
        },
        'promo': ('Lote de Rescate Cierre: Pack Dulce Surtido', 'rescue_pack', 6500, 2900)
    },
    {
        'prefix': 'Smash Burger Truck',
        'cat': 'food-truck',
        'op': 'mobile',
        'plan': 'fidelizacion',
        'badge': '',
        'desc': 'Hamburguesas estilo smash con costra crujiente, queso cheddar fundido y pan brioche tostado.',
        'tags': 'hamburguesa, burger, smash, cheddar, tocino, food truck, carrito, papas',
        'menu': {
            'Smash Burgers': [
                ('Doble Smash Cheese', 'Doble carne smash, doble cheddar, pepinillos y salsa secreta.', 6500, True, True),
                ('Bacon Crispy Burger', 'Doble carne, tocino ahumado crujiente y cebolla caramelizada.', 7200, True, True),
                ('Veggie Smash', 'Medallón de lentejas y champiñones con queso.', 6200, True, False),
            ],
            'Acompañamientos': [
                ('Papas Fritas Corte Fino', 'Crujientes con sal de mar.', 2800, True, False),
            ]
        },
        'promo': None
    },
    {
        'prefix': 'Sabores de Mi Tierra',
        'cat': 'restaurante',
        'op': 'fixed',
        'plan': 'gratis',
        'badge': 'INDAP',
        'desc': 'Cocina chilena casera con ingredientes de agricultores locales: pastel de choclo, cazuelas y empanadas.',
        'tags': 'almuerzo, colacion, comida chilena, cazuela, pastel de choclo, empanadas, casero',
        'menu': {
            'Platos de Fondo': [
                ('Pastel de Choclo en Paila', 'Pino de vacuno, pollo, huevo y aceituna.', 7800, True, True),
                ('Cazuela de Vacuno Casera', 'Con zapallo, choclo, papa y cilantro fresco.', 6900, True, True),
                ('Lomo a lo Pobre', 'Lomo liso, papas fritas caseras, cebolla y 2 huevos.', 9900, True, False),
            ],
            'Entradas': [
                ('Empanada de Pino al Horno', 'Masa tradicional horneada.', 2500, True, False),
            ]
        },
        'promo': ('Menú Colación del Día + Jugo Natural', 'daily_deal', 7500, 5900)
    },
    {
        'prefix': 'Tacos & Burritos El Paso',
        'cat': 'food-truck',
        'op': 'mobile',
        'plan': 'gratis',
        'badge': '',
        'desc': 'Comida callejera mexicana: tacos de birria con consomé, burritos XL y nachos con guacamole.',
        'tags': 'tacos, birria, burrito, nachos, guacamole, mexicana, food truck, carrito',
        'menu': {
            'Tacos y Burritos': [
                ('Trío Tacos de Birria', 'Carne desmechada, queso fundido, cilantro y consomé.', 6800, True, True),
                ('Burrito Norteño XL', 'Tortilla de harina rellena de carne, frijoles, arroz y pico de gallo.', 6400, True, True),
                ('Quesadilla de Pollo Chipotle', 'Con crema ácida y guacamole.', 5500, True, False),
            ]
        },
        'promo': ('2x1 en Tacos de Birria (Hora Valle)', 'combo_2x1', 13600, 6800)
    },
    {
        'prefix': 'Sushi & Nikkei Express',
        'cat': 'restaurante',
        'op': 'fixed',
        'plan': 'pro',
        'badge': '',
        'desc': 'Rolls frescos preparados al momento, handrolls tempura y tablas para compartir.',
        'tags': 'sushi, handroll, nikkei, ceviche, salmon, tempura, tabla, delivery',
        'menu': {
            'Rolls Especiales (10 cortes)': [
                ('Acevichado Roll', 'Camarón furai, palta, envuelto en salmón y salsa acevichada.', 7900, True, True),
                ('Avocado Roll', 'Salmón fresco, queso crema y ciboulette envuelto en palta.', 7200, True, True),
                ('Pollo Teriyaki Tempura', 'Roll caliente crujiente con salsa teriyaki.', 6500, True, False),
            ]
        },
        'promo': ('Tabla 30 Cortes Mixtos', 'daily_deal', 18900, 14900)
    },
    {
        'prefix': 'Café & Libros del Barrio',
        'cat': 'cafeteria',
        'op': 'fixed',
        'plan': 'vitrina',  # Perfil Vitrina sin carta ni precios para probar modo informativo
        'badge': '',
        'desc': 'Rincón literario y café de grano. Ven a leer, trabajar o conversar en un ambiente tranquilo.',
        'tags': 'café, libros, lectura, cowork, te, infusiones, tranquilo, barrio',
        'menu': {},
        'promo': None
    },
    {
        'prefix': 'Parrilla & Sanguchería El Fuego',
        'cat': 'restaurante',
        'op': 'fixed',
        'plan': 'fidelizacion',
        'badge': '',
        'desc': 'Carnes a las brasas, mechadas en pan marraqueta y chorrillanas para compartir.',
        'tags': 'parrilla, carne, mechada, lomito, chorrillana, asado, sandwich, cena',
        'menu': {
            'Sanguchería a las Brasas': [
                ('Mechada Palta Mayo', 'Carne mechada de 6 horas en pan marraqueta crujiente.', 6400, True, True),
                ('Churrasco Chacarero', 'Porotos verdes, tomate, ají verde y mayo.', 6200, True, False),
            ],
            'Para Compartir': [
                ('Chorrillana El Fuego (2-3 pers)', 'Papas caseras, carne picada, cebolla caramelizada y huevos.', 12900, True, True),
            ]
        },
        'promo': None
    },
]


def download_image_bytes(url):
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'MarketCitySeeder/1.0'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            if resp.status == 200:
                return resp.read()
    except Exception:
        return None
    return None


class Command(BaseCommand):
    help = 'Pobla MarketCity con 100 locales (10 por ciudad en 10 ciudades de Chile) asignados al usuario derly.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--limpiar',
            action='store_true',
            help='Elimina todos los comercios, productos, promos y pedidos previos antes de poblar.',
        )
        parser.add_argument(
            '--con-fotos',
            action='store_true',
            help='Descarga fotos reales desde Internet y las convierte automáticamente a WebP.',
        )

    def handle(self, *args, **options):
        if options['limpiar']:
            self.stdout.write(self.style.WARNING('🧹 Limpiando base de datos previa...'))
            Order.objects.all().delete()
            Promotion.objects.all().delete()
            Product.objects.all().delete()
            Business.objects.all().delete()
            AdBanner.objects.all().delete()
            BusinessCategory.objects.all().delete()

        now = timezone.now()
        today_local = timezone.localtime(now)

        # 1. Usuario Dueño Principal: "derly"
        owner_user, created = User.objects.get_or_create(
            username='derly',
            defaults={
                'first_name': 'Derly',
                'last_name': 'Gatica',
                'email': 'derly@marketcity.cl',
                'is_staff': True,
                'is_superuser': True,
            }
        )
        if created:
            owner_user.set_password('marketcity123')
            owner_user.save()
            self.stdout.write(self.style.SUCCESS('👤 Usuario "derly" creado (clave: marketcity123)'))
        else:
            self.stdout.write(self.style.SUCCESS('👤 Usuario "derly" encontrado; se le asignarán los 100 locales.'))

        UserProfile.objects.get_or_create(
            user=owner_user,
            defaults={'phone': '56912345678', 'role': 'admin'}
        )

        # 2. Mantenedores: Únicamente los 3 rubros solicitados
        rubros_spec = [
            ('Cafeterías', 'cafeteria', '☕'),
            ('Restaurantes', 'restaurante', '🍽️'),
            ('Carros Food Truck', 'food-truck', '🚚'),
        ]
        rubros = {}
        for name, slug, icon in rubros_spec:
            obj, _ = BusinessCategory.objects.update_or_create(
                slug=slug,
                defaults={'name': name, 'icon': icon, 'is_active': True}
            )
            rubros[slug] = obj

        # 3. Modalidades Operativas
        op_fixed, _ = OperationType.objects.get_or_create(
            code='fixed_store',
            defaults={'name': 'Local Establecido', 'is_dynamic_gps': False, 'is_active': True}
        )
        op_mobile, _ = OperationType.objects.get_or_create(
            code='mobile_truck',
            defaults={'name': 'Carrito / Food Truck Móvil', 'is_dynamic_gps': True, 'is_active': True}
        )
        op_map = {'fixed': op_fixed, 'mobile': op_mobile}

        # 4. Planes de Membresía (Diferentes niveles de permisos)
        plans_spec = {
            'gratis': {
                'code': 'nivel_0_gratis',
                'name': 'Nivel 0 · Vitrina Gratuita (Con Ads)',
                'tier_level': 0,
                'can_use_catalog': True,
                'can_use_prices': True,
                'can_use_promos': True,
                'can_use_orders': True,
                'hide_ads': False,
                'max_products': 40,
            },
            'fidelizacion': {
                'code': 'nivel_1_fidelizacion',
                'name': 'Nivel 1 · Fidelización Local',
                'tier_level': 1,
                'can_use_catalog': True,
                'can_use_prices': True,
                'can_use_promos': True,
                'can_use_orders': True,
                'hide_ads': True,
                'max_products': 80,
            },
            'pro': {
                'code': 'nivel_2_club_pro',
                'name': 'Nivel 2 · Club Barrio & Horas Valle',
                'tier_level': 2,
                'can_use_catalog': True,
                'can_use_prices': True,
                'can_use_promos': True,
                'can_use_orders': True,
                'hide_ads': True,
                'max_products': 200,
            },
            'rescate': {
                'code': 'nivel_3_rescate',
                'name': 'Nivel 3 · Círculo de Rescate Circular',
                'tier_level': 3,
                'can_use_catalog': True,
                'can_use_prices': True,
                'can_use_promos': True,
                'can_use_orders': True,
                'hide_ads': True,
                'max_products': 200,
            },
            'vitrina': {
                'code': 'perfil_vitrina_base',
                'name': 'Perfil Vitrina (Solo Directorio)',
                'tier_level': 0,
                'can_use_catalog': False,
                'can_use_prices': False,
                'can_use_promos': False,
                'can_use_orders': False,
                'hide_ads': False,
                'max_products': 0,
            },
        }
        plans = {}
        for key, pdata in plans_spec.items():
            p_obj, _ = MembershipPlan.objects.update_or_create(
                code=pdata['code'],
                defaults={
                    'name': pdata['name'],
                    'tier_level': pdata['tier_level'],
                    'can_use_catalog': pdata['can_use_catalog'],
                    'can_use_prices': pdata['can_use_prices'],
                    'can_use_promos': pdata['can_use_promos'],
                    'can_use_orders': pdata['can_use_orders'],
                    'hide_ads': pdata['hide_ads'],
                    'max_products': pdata['max_products'],
                    'is_active': True,
                }
            )
            plans[key] = p_obj

        # Cache en memoria de imágenes descargadas para no repetir peticiones HTTP innecesarias
        downloaded_cache = {}
        if options['con_fotos']:
            self.stdout.write('📸 Descargando banco de imágenes reales para convertir a WebP...')
            for cat_key, urls in IMAGE_BANK.items():
                downloaded_cache[cat_key] = []
                for idx_u, url in enumerate(urls):
                    raw_bytes = download_image_bytes(url)
                    if raw_bytes:
                        downloaded_cache[cat_key].append((f"{cat_key}_{idx_u}.jpg", raw_bytes))
            self.stdout.write(self.style.SUCCESS('📸 Banco de imágenes descargado y listo.'))

        total_created = 0

        # 5. Generar 10 locales por cada una de las 10 ciudades = 100 locales
        for city_block in CITIES_DATA:
            city_name = city_block['city']
            spots = city_block['spots']

            for idx, tpl in enumerate(BUSINESS_TEMPLATES):
                address, ref, lat, lng = spots[idx]
                biz_name = f"{tpl['prefix']} · {city_name}"
                biz_slug = slugify(f"{tpl['prefix']}-{city_name}")

                # Variar estados operativos reales (Abiertos, Cierra pronto, Cerrados)
                if idx in (0, 1, 2, 3, 4, 5, 7):
                    status_val = 'open'
                    shift_end = now + timedelta(hours=random.choice([3, 4, 5]))
                elif idx == 6:
                    # Cierra pronto (<= 40 min)
                    status_val = 'open'
                    shift_end = now + timedelta(minutes=25)
                else:
                    status_val = 'closed'
                    shift_end = None

                # Excepciones individuales Capa 2 en algunos locales para probar matriz de permisos
                admin_orders_override = False if (idx == 5 and city_name in ('Hualpén', 'Santiago')) else None
                admin_promos_override = True if (idx == 4 and city_name == 'Concepción') else None

                biz, _ = Business.objects.update_or_create(
                    slug=biz_slug,
                    defaults={
                        'owner': owner_user,
                        'name': biz_name,
                        'category': rubros[tpl['cat']],
                        'operation_type': op_map[tpl['op']],
                        'membership_plan': plans[tpl['plan']],
                        'institutional_badge': tpl['badge'],
                        'description': tpl['desc'],
                        'search_tags': tpl['tags'],
                        'address': address,
                        'commune': city_name,
                        'location_reference': ref,
                        'latitude': lat,
                        'longitude': lng,
                        'last_gps_update': now,
                        'phone_whatsapp': f"569{random.randint(40000000, 99999999)}",
                        'current_status': status_val,
                        'current_shift_ends_at': shift_end,
                        'auto_open': True,
                        'auto_close': True,
                        'table_count': 12 if tpl['op'] == 'fixed' else 0,
                        'accepts_dine_in': (tpl['op'] == 'fixed'),
                        'accepts_pickup': True,
                        'accepts_delivery': (idx % 2 == 0),
                        'accepts_cash': True,
                        'accepts_transfer': True,
                        'accepts_card': True,
                        'admin_show_orders': admin_orders_override,
                        'admin_show_promos': admin_promos_override,
                        'is_approved': True,
                        'is_featured': (idx in (0, 1)),
                        'is_active': True,
                    }
                )

                # Asignar foto de portada si se ejecutó con --con-fotos
                if options['con_fotos'] and downloaded_cache.get(tpl['cat']) and not biz.cover_photo:
                    fname, img_bytes = random.choice(downloaded_cache[tpl['cat']])
                    biz.cover_photo.save(fname, ContentFile(img_bytes), save=True)

                # Horarios semanales (Lunes a Domingo)
                for day_num in range(1, 8):
                    BusinessSchedule.objects.update_or_create(
                        business=biz,
                        day=day_num,
                        defaults={
                            'opening_time': time(8, 30) if tpl['cat'] == 'cafeteria' else time(12, 0),
                            'closing_time': time(21, 30) if tpl['cat'] == 'cafeteria' else time(23, 30),
                            'is_closed': False,
                        }
                    )

                # Categorías y productos de la carta
                first_product = None
                cat_imgs = downloaded_cache.get(tpl['cat'], [])
                for c_idx, (cat_name, prods) in enumerate(tpl['menu'].items()):
                    cat_obj, _ = ProductCategory.objects.get_or_create(
                        business=biz,
                        name=cat_name,
                        defaults={'order': c_idx}
                    )
                    for p_idx, (p_name, p_desc, p_price, p_avail, p_star) in enumerate(prods):
                        prod_obj, _ = Product.objects.update_or_create(
                            business=biz,
                            name=p_name,
                            defaults={
                                'category': cat_obj,
                                'description': p_desc,
                                'base_price': p_price,
                                'is_available': p_avail,
                                'is_star_item': p_star,
                            }
                        )
                        if options['con_fotos'] and cat_imgs and not prod_obj.image:
                            fname, img_bytes = cat_imgs[(p_idx + c_idx) % len(cat_imgs)]
                            prod_obj.image.save(fname, ContentFile(img_bytes), save=True)

                        if not first_product:
                            first_product = prod_obj

                # Promoción o Lote de Rescate
                if tpl['promo']:
                    p_title, p_type, p_orig, p_final = tpl['promo']
                    Promotion.objects.update_or_create(
                        business=biz,
                        title=p_title,
                        defaults={
                            'product': first_product,
                            'promo_type': p_type,
                            'original_price': p_orig,
                            'promo_price': p_final,
                            'valid_from': now - timedelta(minutes=30),
                            'valid_until': now + timedelta(hours=random.choice([2, 3, 4])),
                            'is_active': True,
                        }
                    )

                # Telemetría inicial para reportes en Panel Locatario y SuperAdmin
                for _ in range(random.randint(4, 15)):
                    AnalyticsEvent.objects.create(
                        business=biz,
                        event_type=random.choice(['qr_scan', 'web_view', 'click_whatsapp', 'click_map']),
                        source=random.choice(['qr', 'web'])
                    )

                total_created += 1

            self.stdout.write(f"  ✓ {city_name}: 10 locales creados.")

        # 6. Crear pedidos de prueba en los primeros locales de Hualpén y Concepción
        sample_businesses = Business.objects.filter(
            commune__in=['Hualpén', 'Concepción'],
            products__isnull=False
        ).distinct()[:4]

        for sb in sample_businesses:
            if not sb.orders.exists():
                prods = list(sb.products.filter(is_available=True)[:2])
                if prods:
                    orden = Order.objects.create(
                        business=sb,
                        customer_name='Cliente Prueba Barrio',
                        customer_phone='56987654321',
                        delivery_type='pickup',
                        payment_method='cash',
                        payment_amount=15000,
                        status='pending',
                        notes='Para retirar en 15 minutos.'
                    )
                    for p in prods:
                        OrderItem.objects.create(
                            order=orden,
                            product=p,
                            product_name=p.name,
                            unit_price=p.base_price,
                            quantity=1
                        )
                    orden.recalculate_totals()

        # 7. Banners Publicitarios Segmentados
        AdBanner.objects.get_or_create(
            title='¿Tienes una Cafetería, Restaurante o Food Truck?',
            defaults={
                'subtitle': 'Activa tu Carta QR gratis y recibe pedidos directos a tu WhatsApp en todo Chile.',
                'target_url': 'https://gaticaderly.pythonanywhere.com/panel/login/',
                'cta_text': 'Sumar mi local',
                'target_commune': '',
                'valid_until': today_local + timedelta(days=90),
                'is_active': True,
            }
        )

        self.stdout.write(self.style.SUCCESS(
            f'\n🎉 ¡Listo! Se crearon {total_created} locales (10 por ciudad en 10 ciudades) asignados al usuario "{owner_user.username}".'
        ))