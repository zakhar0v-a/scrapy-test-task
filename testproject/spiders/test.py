import scrapy
import time
import re
from urllib.parse import urlparse, urlencode

class TestSpider(scrapy.Spider):
    name = "test"
    allowed_domains = ["alkoteka.com"]

    PROXIES = [
        # "http://115.74.157.90:1080", бесплатный прокси
        # "http://98.76.54.32:3128",
    ]

    START_URLS = [
        "https://alkoteka.com/catalog/slaboalkogolnye-napitki-2/options-categories_pivo",
        "https://alkoteka.com/catalog/krepkiy-alkogol/options-categories_dzhin",
        "https://alkoteka.com/catalog/vino/options-sortovoi-sostav_sovinon-blan",
    ]

    MARKETING_BADGES = {"скидка", "новинка", "до -10% онлайн"}

    LIST_URL = "https://alkoteka.com/web-api/v1/product"
    DETAIL_URL_TMPL = "https://alkoteka.com/web-api/v1/product/{slug}?city_uuid={city_uuid}"

    city_uuid = "4a70f9e0-46ae-11e7-83ff-00155d026416" # Краснодар
    per_page = 20

    custom_settings = {
        "DOWNLOADER_MIDDLEWARES": {
            "testproject.middlewares.RandomProxyMiddleware": 540, # выбор и прокидывание proxy в request.meta["proxy"]
            "scrapy.downloadermiddlewares.httpproxy.HttpProxyMiddleware": 550, # использование proxy из request.meta["proxy"]
            "testproject.middlewares.TestprojectDownloaderMiddleware": 560, # обработка Retry-After (при 429)
        },

        "LOG_LEVEL": "INFO",

        "ROBOTSTXT_OBEY": False,

        "DOWNLOAD_TIMEOUT": 20,

        "CONCURRENT_REQUESTS": 3,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 3,

        "DOWNLOAD_DELAY": 0.45,
        "RANDOMIZE_DOWNLOAD_DELAY": True,

        "AUTOTHROTTLE_ENABLED": True,
        "AUTOTHROTTLE_START_DELAY": 0.4,
        "AUTOTHROTTLE_MAX_DELAY": 10.0,
        "AUTOTHROTTLE_TARGET_CONCURRENCY": 1.5,

        "RETRY_TIMES": 8,
        "RETRY_HTTP_CODES": [429],
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen_by_task = {}

    # ---------- utils ----------
    def task_from_category_url(self, url: str) -> dict:
        """
        Парсит ссылку вида:
          https://alkoteka.com/catalog/<root_category_slug>/options-<key>_<value>[/options-...]
        -> { referer, root_category_slug, options{key:[vals]} }
        """
        p = urlparse(url)
        parts = p.path.strip("/").split("/")

        if len(parts) < 2 or parts[0] != "catalog":
            raise ValueError(f"Not a catalog url: {url}")

        root_category_slug = parts[1]
        tail = parts[2:]

        options = {}
        for seg in tail:
            m = re.match(r"^options-([a-z0-9\-]+)_(.+)$", seg)
            if not m:
                continue
            key = m.group(1)
            val = m.group(2)
            options.setdefault(key, []).append(val)

        return {"referer": url, "root_category_slug": root_category_slug, "options": options}

    def build_list_url(self, task: dict, page: int) -> str:
        params = {
            "city_uuid": self.city_uuid,
            "root_category_slug": task["root_category_slug"],
            "page": page,
            "per_page": self.per_page,
        }
        for key, vals in (task.get("options") or {}).items():
            params[f"options[{key}][]"] = vals

        return f"{self.LIST_URL}?{urlencode(params, doseq=True)}"

    def strip_html(self, s: str) -> str:
        if not s:
            return ""
        s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
        s = re.sub(r"<[^>]+>", "", s)
        return re.sub(r"\s+", " ", s).strip()

    def sale_tag(self, current, original) -> str:
        try:
            c = float(current)
            o = float(original)
        except Exception:
            return ""
        if o and c and o > c:
            d = round((1 - c / o) * 100)
            return f"Скидка {d}%" if d > 0 else ""
        return ""

    # ---------- Scrapy flow ----------
    def start_requests(self):
        for task_id, cat_url in enumerate(self.START_URLS):
            task = self.task_from_category_url(cat_url)
            self.seen_by_task[task_id] = set()

            url = self.build_list_url(task, page=1)
            yield scrapy.Request(
                url=url,
                headers={"Accept": "application/json", "Referer": task["referer"]},
                callback=self.parse_list,
                meta={"task_id": task_id, "task": task, "page": 1},
            )

    def parse_list(self, response):
        task_id = response.meta["task_id"]
        task = response.meta["task"]
        page = response.meta["page"]

        data = response.json()
        results = data.get("results", []) or []
        meta = data.get("meta", {}) or {}

        # 1) запросы в детальный api
        for p in results:
            slug = p.get("slug")
            if not slug:
                continue

            if slug in self.seen_by_task[task_id]:
                continue
            self.seen_by_task[task_id].add(slug)

            detail_url = self.DETAIL_URL_TMPL.format(slug=slug, city_uuid=self.city_uuid)
            yield scrapy.Request(
                url=detail_url,
                headers={"Accept": "application/json", "Referer": task["referer"]},
                callback=self.parse_detail,
                meta={
                    "task": task,
                    "task_id": task_id,
                    "list_page": meta.get("current_page") or page,
                    "list_item": p,  # из листинга (url/image/price иногда полезны)
                },
            )

        # 2) проходим по всем страницам до конца
        has_more = bool(meta.get("has_more_pages"))
        current_page = int(meta.get("current_page") or page)

        if has_more:
            next_url = self.build_list_url(task, page=current_page + 1)
            yield scrapy.Request(
                url=next_url,
                headers={"Accept": "application/json", "Referer": task["referer"]},
                callback=self.parse_list,
                meta={"task_id": task_id, "task": task, "page": current_page + 1},
            )

    def parse_detail(self, response):

        task = response.meta["task"]
        list_item = response.meta.get("list_item") or {}

        data = response.json()
        product = data.get("results", {}) or {}

        # --- timestamp ---
        ts = int(time.time())

        # --- RPC ---
        vendor_code = product.get("vendor_code")
        uuid_ = product.get("uuid")
        RPC = str(vendor_code) if vendor_code is not None else str(uuid_)

        # --- url ---
        url = product.get("product_url") or list_item.get("product_url") or ""

        # --- title ---
        name = (product.get("name") or "").strip()
        volume = ""
        for fl in product.get("filter_labels", []) or []:
            if fl.get("filter") == "obem":
                volume = (fl.get("title") or "").strip()
                break

        title = name
        if volume and volume not in title:
            title = f"{title}, {volume}"

        # --- marketing_tags ---

        marketing_tags = []

        for fl in product.get("filter_labels", []) or []:
            title = (fl.get("title") or "").strip()
            if not title:
                continue

            if title.lower() not in self.MARKETING_BADGES:
                continue

            marketing_tags.append(title)

        marketing_tags = list(dict.fromkeys(marketing_tags)) # убираем дубликаты с сохранением порядка

        # --- brand + metadata ---
        metadata = {}

        # __description
        desc_text = ""
        for tb in product.get("text_blocks", []) or []:
            if (tb.get("title") or "").strip().lower() == "описание":
                desc_text = self.strip_html(tb.get("content") or "")
                break
        metadata["__description"] = desc_text

        brand = ""
        for block in product.get("description_blocks", []) or []:
            key = str(block.get("title") or "").strip()
            values = block.get("values") or []
            if not key or not values:
                continue

            v0 = values[0]
            if not isinstance(v0, dict):
                # если вдруг это не dict, приводим к строке и сохраняем как есть
                val = str(v0).strip()
            else:
                raw_val = v0.get("name")
                if raw_val is None:
                    # иногда может быть другая структура
                    raw_val = v0.get("title") if "title" in v0 else v0.get("value")
                if raw_val is None:
                    continue
                val = str(raw_val).strip()

            if not val:
                continue

            metadata[key] = val

            if str(block.get("code") or "").lower() == "brand" or key.lower() == "бренд":
                brand = val

        # --- section ---
        section = []
        cur = product.get("category") or {}
        chain = []
        while isinstance(cur, dict) and cur:
            nm = (cur.get("name") or "").strip()
            if nm:
                chain.append(nm)
            cur = cur.get("parent")
        section = list(reversed(chain))

        # --- price_data ---
        current = product.get("price")
        original = product.get("prev_price") or product.get("offline_price") or current
        price_data = {
            "current": float(current) if current is not None else 0.0,
            "original": float(original) if original is not None else 0.0,
            "sale_tag": self.sale_tag(current, original),
        }

        # --- stock ---
        stock = {
            "in_stock": bool(product.get("available")),
            "count": int(product.get("quantity_total") or 0),
        }

        # --- assets ---
        main_image = product.get("image_url") or list_item.get("image_url") or ""
        assets = {
            "main_image": main_image,
            "set_images": [],
            "view360": [],
            "video": [],
        }

        # --- variants ---
        variants = 1

        yield {
            "timestamp": ts,
            "RPC": RPC,
            "url": url,
            "title": title,
            "marketing_tags": marketing_tags,
            "brand": brand,
            "section": section,
            "price_data": price_data,
            "stock": stock,
            "assets": assets,
            "metadata": metadata,
            "variants": variants,
        }