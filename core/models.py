from django.db import models


class DailyCount(models.Model):
    """Cuántas veces pasó algo cada día. No guarda quién lo hizo."""

    day = models.DateField()
    name = models.CharField(max_length=40)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "name"], name="unique_count_per_day",
            ),
        ]
