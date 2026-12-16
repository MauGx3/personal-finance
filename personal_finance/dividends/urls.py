from rest_framework.routers import SimpleRouter

from personal_finance.dividends.views import DividendReceiptViewSet
from personal_finance.dividends.views import ProventoEventViewSet

router = SimpleRouter()
router.register(
    "dividends/events", ProventoEventViewSet, basename="dividends-event"
)
router.register(
    "dividends/receipts", DividendReceiptViewSet, basename="dividends-receipt"
)

urlpatterns = router.urls
