from scrapy import signals
import random
import time

class TestprojectDownloaderMiddleware:
    # Not all methods need to be defined. If a method is not defined,
    # scrapy acts as if the downloader middleware does not modify the
    # passed objects.

    @classmethod
    def from_crawler(cls, crawler):
        # This method is used by Scrapy to create your spiders.
        s = cls()
        crawler.signals.connect(s.spider_opened, signal=signals.spider_opened)
        return s

    def process_request(self, request, spider):
        # Called for each request that goes through the downloader
        # middleware.

        # Must either:
        # - return None: continue processing this request
        # - or return a Response object
        # - or return a Request object
        # - or raise IgnoreRequest: process_exception() methods of
        #   installed downloader middleware will be called
        return None

    def process_response(self, request, response, spider):
        if response.status == 429:
            retry_after = response.headers.get("Retry-After")

            if retry_after:
                try:
                    delay = int(retry_after.decode())
                except Exception:
                    delay = 5

                spider.logger.warning(
                    f"[429] Retry-After received: {delay}s | URL: {request.url}"
                )

                time.sleep(delay)

                return request.replace(dont_filter=True)

            else:
                spider.logger.warning(
                    f"[429] No Retry-After header | URL: {request.url}"
                )

        return response

    def process_exception(self, request, exception, spider):
        # Called when a download handler or a process_request()
        # (from other downloader middleware) raises an exception.

        # Must either:
        # - return None: continue processing this exception
        # - return a Response object: stops process_exception() chain
        # - return a Request object: stops process_exception() chain
        pass

    def spider_opened(self, spider):
        spider.logger.info("Spider opened: %s" % spider.name)

class RandomProxyMiddleware:
    def process_request(self, request, spider):
        proxies = getattr(spider, "PROXIES", None)
        if not proxies:
            return

        proxy = random.choice(proxies)
        request.meta["proxy"] = proxy

        spider.logger.info(f"Using proxy: {request.meta['proxy']}")
