from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.model import Counter


async def next_value(db: AsyncSession, name: str) -> int:
    """Increment and return a named counter; the row lock serializes concurrent callers."""
    counter = await db.scalar(select(Counter).where(Counter.name == name).with_for_update())
    if counter is None:
        counter = Counter(name=name, value=0)
        db.add(counter)
    counter.value = (counter.value or 0) + 1
    await db.flush()
    return counter.value


async def next_customer_no(db: AsyncSession) -> str:
    return f"CUS-{await next_value(db, 'customer'):06d}"


async def next_inquiry_no(db: AsyncSession, year: int) -> str:
    return f"INQ-{year}-{await next_value(db, f'inquiry-{year}'):05d}"


async def next_complaint_no(db: AsyncSession) -> str:
    return f"CMP-{await next_value(db, 'complaint'):06d}"
