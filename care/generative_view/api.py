import logging
import time

from django.conf import settings
from django_ratelimit.core import is_ratelimited
from drf_spectacular.utils import extend_schema
from pydantic import ValidationError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from care.generative_view.composer import ComposeFailedError, compose
from care.generative_view.schema import RecipeSchemaError
from care.generative_view.spec import ComposeRequestSpec, ComposeResponseSpec

logger = logging.getLogger(__name__)


def _user_key(group, request):
    return str(request.user.pk)


class ComposeViewAPIView(APIView):
    """
    Turn a clinician's description of a view into a recipe the frontend draws.

    The call carries no patient data and reads none: it only arranges blocks
    from the menu in the request. Any signed-in user may call it.
    """

    @extend_schema(
        tags=["generative_view"],
        request=ComposeRequestSpec,
        responses={200: ComposeResponseSpec},
    )
    def post(self, request, *args, **kwargs):
        if not settings.GENERATIVE_VIEW_ENABLED:
            return Response(
                {"detail": "Generative views are not enabled"},
                status=status.HTTP_404_NOT_FOUND,
            )
        if not settings.DISABLE_RATELIMIT and is_ratelimited(
            request,
            group="generative-view-compose",
            key=_user_key,
            rate=settings.GENERATIVE_VIEW_RATE_LIMIT,
            increment=True,
        ):
            return Response(
                {"detail": "Too many requests. Try again later."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        try:
            spec = ComposeRequestSpec.model_validate(request.data)
        except ValidationError as error:
            return Response(
                {
                    "errors": [
                        {
                            "type": "validation_error",
                            "loc": list(item["loc"]),
                            "msg": item["msg"],
                        }
                        for item in error.errors(include_url=False)
                    ]
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        started = time.monotonic()
        try:
            result = compose(spec)
        except RecipeSchemaError as error:
            return Response(
                {"errors": [{"type": "validation_error", "msg": str(error)}]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except ComposeFailedError as error:
            # Who asked and when, never what they typed: the text is theirs.
            logger.warning(
                "generative_view compose failed user=%s reason=%s chars=%d",
                request.user.external_id,
                error.reason,
                len(spec.request),
            )
            return Response(
                {"detail": "The view could not be composed", "reason": error.reason},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        logger.info(
            "generative_view compose user=%s outcome=%s provider=%s model=%s "
            "chars=%d ms=%d",
            request.user.external_id,
            result.outcome.value,
            result.provider,
            result.model,
            len(spec.request),
            (time.monotonic() - started) * 1000,
        )
        return Response(result.model_dump(mode="json"))
