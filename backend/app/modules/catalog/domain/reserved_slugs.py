# Ссылки на точки, которые нельзя занять. Страница точки живёт на корне
# сайта (donseller.ru/<ссылка>), там же — разделы самого сайта. Поэтому
# заняты:
# - адреса сайта сейчас — полноту сверяет тест с маршрутами приложения;
# - возможные будущие страницы — по-английски и по-русски латиницей;
# - регионы и города — под будущие страницы городов, и чтобы точка
#   не выдавала себя за страницу города.
# Русские слова и города — латиницей по той же схеме, что подсказка ссылки
# в форме (trade-point-slug.js): х → h, ц → ts, щ → sch, ю → yu, я → ya,
# ё → e, й → y, ь и ъ пропускаются.
# Служебные имена резервируются заранее: занятую точкой ссылку потом
# не отнять. Новые слова добавляются выпуском

# Первые части адресов сайта сейчас
SITE_PAGES = frozenset({
    "account", "confirm-email", "docs", "health", "login", "logout", "openapi",
    "password-reset", "privacy", "redoc", "register", "static",
})

# Возможные будущие страницы и служебные слова
FUTURE_PAGES = frozenset({
    "about", "abuse", "admin", "api", "app", "apps", "assets", "blog", "bot",
    "brand", "brands", "buyer", "buyers", "careers", "cart", "catalog",
    "categories", "category", "cdn", "chat", "checkout", "cities", "city",
    "compare", "contact", "contacts", "cookies", "delete", "delivery", "demo",
    "dev", "edit", "email", "faq", "favicon", "favorites", "feed", "files",
    "help", "images", "img", "jobs", "legal", "mail", "map", "market",
    "markets", "max", "media", "messages", "mobile", "moderation", "new",
    "news", "notifications", "null", "offer", "official", "order", "orders",
    "partners", "payment", "point", "points", "pricing", "pro", "product",
    "products", "profile", "promo", "region", "regions", "reviews", "robots",
    "rss", "rules", "sale", "sales", "search", "security", "seller", "sellers",
    "settings", "shop", "shops", "sitemap", "staging", "status", "store",
    "stores", "support", "system", "tariffs", "telegram", "terms", "test",
    "undefined", "uploads", "user", "users", "vk", "www",
})

FUTURE_PAGES_IN_RUSSIAN = frozenset({
    "aktsii", "brendy", "dostavka", "goroda", "izbrannoe", "kabinet", "karta",
    "katalog", "kategorii", "kontakty", "korzina", "magazin", "magaziny",
    "nastroyki", "novosti", "o-nas", "oferta", "oplata", "otzyvy", "partneram",
    "podderzhka", "poisk", "pokupatel", "pokupatelyam", "pomosch", "pravila",
    "prodavets", "prodavtsam", "profil", "rasprodazha", "regiony",
    "registratsiya", "rynki", "rynok", "skidki", "soobscheniya", "tarify",
    "tochka", "tochki", "tovar", "tovary", "vakansii", "vhod", "voprosy",
    "vyhod", "zakazy",
})

REGIONS = frozenset({"dnr", "donbass", "krym", "lnr", "rf", "rossiya", "russia"})

# Города ДНР — те же, что в справочнике городов
DNR_CITIES = frozenset({
    "amvrosievka", "avdeevka", "debaltsevo", "dokuchaevsk", "donetsk",
    "enakievo", "gorlovka", "hartsyzsk", "ilovaysk", "kirovskoe",
    "komsomolskoe", "makeevka", "mariupol", "mospino", "novoazovsk",
    "shahtersk", "snezhnoe", "svetlodarsk", "torez", "uglegorsk", "volnovaha",
    "yasinovataya", "zhdanovka", "zugres",
})

# Города ЛНР, Запорожской и Херсонской областей, Крыма
NEW_REGIONS_CITIES = frozenset({
    "alchevsk", "alushta", "antratsit", "berdyansk", "bryanka", "dzhankoy",
    "energodar", "evpatoriya", "feodosiya", "genichesk", "herson", "kadievka",
    "kahovka", "kerch", "krasnyy-luch", "lisichansk", "lugansk", "melitopol",
    "novaya-kahovka", "rovenki", "rubezhnoe", "sevastopol", "severodonetsk",
    "simferopol", "starobelsk", "stahanov", "sverdlovsk", "yalta",
    "zaporozhe",
})

# Центры субъектов РФ и города от 100 тысяч жителей
RUSSIAN_CITIES = frozenset({
    "abakan", "achinsk", "almetevsk", "anadyr", "angarsk", "arhangelsk",
    "armavir", "artem", "arzamas", "astrahan", "balakovo", "balashiha",
    "barnaul", "bataysk", "belgorod", "berdsk", "berezniki", "biysk",
    "birobidzhan", "blagoveschensk", "bratsk", "bryansk", "chehov",
    "cheboksary", "chelyabinsk", "cherepovets", "cherkessk", "chita",
    "derbent", "dimitrovgrad", "dolgoprudnyy", "domodedovo", "dzerzhinsk",
    "ekaterinburg", "elektrostal", "elets", "elista", "engels", "essentuki",
    "glazov", "gorno-altaysk", "groznyy", "habarovsk", "hanty-mansiysk",
    "hasavyurt", "himki", "irkutsk", "ivanovo", "izhevsk", "kaliningrad",
    "kaluga", "kamensk-shahtinskiy", "kamensk-uralskiy", "kamyshin",
    "kaspiysk", "kazan", "kemerovo", "kirov", "kislovodsk", "kolomna",
    "komsomolsk-na-amure", "kopeysk", "korolev", "kostroma", "kovrov",
    "krasnodar", "krasnogorsk", "krasnoyarsk", "kurgan", "kursk", "kyzyl",
    "lipetsk", "lyubertsy", "magadan", "magas", "magnitogorsk", "mahachkala",
    "maykop", "mezhdurechensk", "miass", "moskva", "murmansk", "murom",
    "mytischi", "naberezhnye-chelny", "nahodka", "nalchik", "naryan-mar",
    "nazran", "nefteyugansk", "neftekamsk", "nevinnomyssk", "nizhnekamsk",
    "nizhnevartovsk", "nizhniy-novgorod", "nizhniy-tagil", "noginsk",
    "norilsk", "novocheboksarsk", "novocherkassk", "novokuybyshevsk",
    "novokuznetsk", "novomoskovsk", "novorossiysk", "novoshahtinsk",
    "novosibirsk", "novyy-urengoy", "noyabrsk", "obninsk", "odintsovo",
    "oktyabrskiy", "omsk", "orehovo-zuevo", "orel", "orenburg", "orsk",
    "penza", "perm", "pervouralsk", "petropavlovsk-kamchatskiy",
    "petrozavodsk", "podolsk", "prokopevsk", "pskov", "pushkino",
    "pyatigorsk", "ramenskoe", "reutov", "rostov-na-donu", "rubtsovsk",
    "rybinsk", "ryazan", "salavat", "salehard", "samara", "sankt-peterburg",
    "saransk", "sarapul", "saratov", "schelkovo", "serpuhov", "sergiev-posad",
    "seversk", "severodvinsk", "shahty", "smolensk", "sochi", "staryy-oskol",
    "stavropol", "sterlitamak", "surgut", "syktyvkar", "syzran", "taganrog",
    "tambov", "tobolsk", "tolyatti", "tomsk", "tula", "tver", "tyumen",
    "ufa", "ulan-ude", "ulyanovsk", "ussuriysk", "velikie-luki",
    "velikiy-novgorod", "vidnoe", "vladikavkaz", "vladimir", "vladivostok",
    "volgodonsk", "volgograd", "vologda", "volzhskiy", "voronezh", "votkinsk",
    "yakutsk", "yaroslavl", "yoshkar-ola", "yuzhno-sahalinsk", "zelenodolsk",
    "zheleznogorsk", "zhukovskiy", "zlatoust",
})

# Известные сокращения и названия городов
CITY_ABBREVIATIONS = frozenset({"ekb", "moscow", "msk", "nn", "nsk", "piter", "spb"})

RESERVED_SLUGS = (
    SITE_PAGES
    | FUTURE_PAGES
    | FUTURE_PAGES_IN_RUSSIAN
    | REGIONS
    | DNR_CITIES
    | NEW_REGIONS_CITIES
    | RUSSIAN_CITIES
    | CITY_ABBREVIATIONS
)

# Названия проекта: ссылку, в которой они есть, занять нельзя —
# donseller-official выглядела бы страницей самого сайта. agorika —
# второе рабочее название из задания
BRAND_NAMES = ("donseller", "agorika")
