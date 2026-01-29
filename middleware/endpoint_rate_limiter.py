"""
Endpoint-Specific Rate Limiter

Provides decorators for applying custom rate limits to specific endpoints.
While global rate limiting protects the entire API, endpoint-specific limits
protect expensive or abuse-prone operations.
"""
import logging
import functools
from typing import Any, Callable
from fastapi import Request, HTTPException, status
from config.redis_config import get_redis_client

logger = logging.getLogger(__name__)


class EndpointRateLimiter:
    """
    Decorator for endpoint-specific rate limiting

    Usage:
        @app.post("/order_details")
        @EndpointRateLimiter(calls=10, period=60)
        async def create_order(data: OrderSchema):
            ...

    This allows 10 order creations per 60 seconds per IP address.
    """

    def __init__(self, calls: int, period: int):
        """
        Initialize rate limiter

        Args:
            calls: Maximum number of calls allowed
            period: Time period in seconds
        """
        self.calls = calls
        self.period = period
        # Removed self.redis_client = get_redis_client() from here

    def __call__(self, func: Callable) -> Callable:
        """
        Decorator implementation

        Args:
            func: The function to rate limit

        Returns:
            Wrapped function with rate limiting
        """
        @functools.wraps(func)
        async def wrapper(*args, **kwargs): # Removed controller_instance from signature
            # Dynamically get the redis_client when the wrapper is called
            # This ensures that if get_redis_client is patched, the patched version is used.
            redis_client = get_redis_client()
            enabled = redis_client is not None

            # Get the request object from args or kwargs
            request = None
            for arg in args:
                if isinstance(arg, Request):
                    request = arg
                    break
            if not request:
                # Handle case where Request is not directly in args (e.g., if it's a kwarg)
                request = kwargs.get("request")

            if not request:
                logger.error(f"Request object not found in arguments for {func.__name__}")
                return await func(*args, **kwargs) # Removed controller_instance


            # Get client IP
            client_ip = request.client.host if request.client else "unknown"

            # Build rate limit key for this endpoint
            endpoint_path = request.url.path
            key = f"rate_limit:endpoint:{endpoint_path}:{client_ip}"

            # Check if Redis is available
            if not enabled:
                logger.warning(
                    f"⚠️ Endpoint rate limiting disabled for {func.__name__} (Redis not available). "
                    "Requests will be allowed without restriction."
                )
                return await func(*args, **kwargs) # Removed controller_instance

            try:
                # Get current request count
                current = await redis_client.get(key) # Use await here

                if current is None:
                    # First request in this period
                    pipe = redis_client.pipeline()
                    pipe.set(key, 1)
                    pipe.expire(key, self.period)
                    await pipe.execute() # Use await here
                    remaining = self.calls - 1
                else:
                    current = int(current)

                    if current >= self.calls:
                        # Rate limit exceeded
                        ttl = await redis_client.ttl(key) # Use await here
                        logger.warning(
                            f"🚫 Endpoint rate limit exceeded for {client_ip} "
                            f"on {endpoint_path}: {current}/{self.calls}"
                        )
                        raise HTTPException(
                            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail=f"Rate limit exceeded for this endpoint. "
                                   f"Maximum {self.calls} requests per {self.period} seconds. "
                                   f"Try again in {ttl} seconds.",
                            headers={
                                "X-RateLimit-Limit": str(self.calls),
                                "X-RateLimit-Remaining": "0",
                                "X-RateLimit-Reset": str(ttl),
                                "Retry-After": str(ttl),
                            }
                        )

                    # Increment counter
                    await redis_client.incr(key) # Use await here
                    remaining = self.calls - current - 1

                # Execute the endpoint
                logger.debug(
                    f"Endpoint rate limit check passed for {client_ip} "
                    f"on {endpoint_path}: {remaining} remaining"
                )
                return await func(*args, **kwargs) # Removed controller_instance

            except HTTPException:
                raise
            except Exception as e:
                logger.error(f"❌ Error in endpoint rate limiting for {func.__name__}: {e}. "
                             "Failing open and allowing request.")
                # Fail open - allow request if rate limiting fails
                return await func(*args, **kwargs) # Removed controller_instance

        return wrapper


# =============================================================================
# PRESET RATE LIMITERS FOR COMMON USE CASES
# =============================================================================

# Strict limit for order creation (prevents spam orders)
order_rate_limit = EndpointRateLimiter(calls=10, period=60)  # 10 orders/min

# Moderate limit for client creation (prevents account spam)
client_rate_limit = EndpointRateLimiter(calls=5, period=60)  # 5 clients/min

# Strict limit for reviews (prevents review bombing)
review_rate_limit = EndpointRateLimiter(calls=3, period=60)  # 3 reviews/min

# Generous limit for searches (allow frequent searches)
search_rate_limit = EndpointRateLimiter(calls=30, period=60)  # 30 searches/min


# =============================================================================
# USAGE EXAMPLES
# =============================================================================
"""
# Example 1: Protect order creation endpoint
from middleware.endpoint_rate_limiter import order_rate_limit

@router.post("/")
@order_rate_limit
async def create_order(
    request: Request,
    order: OrderSchema,
    db: Session = Depends(get_db)
):
    service = OrderService(db)
    return service.save(order)


# Example 2: Custom rate limit
from middleware.endpoint_rate_limiter import EndpointRateLimiter

custom_limiter = EndpointRateLimiter(calls=20, period=300)  # 20 per 5 minutes

@router.post("/expensive-operation")
@custom_limiter
async def expensive_operation(request: Request):
    # Expensive computation here
    return result


# Example 3: Multiple rate limiters
# Apply both global (via middleware) and endpoint-specific limits

# Global: 100 requests/min to entire API
# Endpoint: 10 order creations/min

# If user hits 100 requests/min globally → 429 from middleware
# If user hits 10 order creations/min → 429 from endpoint limiter
"""