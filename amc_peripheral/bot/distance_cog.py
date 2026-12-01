"""``/distance`` — road distance between two Motor Town places.

Answers "how far is X from Y" with the actual driving distance along the game's
own roads, not the straight line. Purely local: no API calls, no DB.
"""

from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from . import road_distance

log = logging.getLogger(__name__)


async def _name_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    names = await asyncio.to_thread(road_distance.search_names, current, 25)
    return [app_commands.Choice(name=n[:100], value=n[:100]) for n in names]


class DistanceCog(commands.Cog):
    """Road-distance lookups."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="distance",
        description="Driving distance between two Motor Town places (along the game's roads)",
    )
    @app_commands.describe(
        origin="Starting place, or coordinates as x,y",
        destination="Destination place, or coordinates as x,y",
    )
    @app_commands.autocomplete(
        origin=_name_autocomplete, destination=_name_autocomplete
    )
    async def distance(
        self, interaction: discord.Interaction, origin: str, destination: str
    ):
        await interaction.response.defer(thinking=True)
        try:
            result = await asyncio.to_thread(
                road_distance.distance, origin, destination
            )
        except road_distance.UnknownPlace as exc:
            hint = (
                ", ".join(exc.suggestions)
                or "try a place name from /distance autocomplete"
            )
            await interaction.followup.send(
                f"Unknown place `{exc.spec}`. Closest matches: {hint}", ephemeral=True
            )
            return
        except Exception:
            log.exception("road distance failed for %r -> %r", origin, destination)
            await interaction.followup.send(
                "Could not compute that route — the road graph may be missing or the "
                "points are not connected by road.",
                ephemeral=True,
            )
            return

        if result["road_km"] is None:
            await interaction.followup.send(
                f"{result['origin']['name']} and {result['destination']['name']} are not "
                f"connected by road (straight line {result['straight_km']:.1f} km).",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title=f"{result['origin']['name']} → {result['destination']['name']}",
            description=f"**{result['road_km']:.1f} km** by road",
            colour=discord.Colour.blurple(),
        )
        embed.add_field(
            name="Straight line",
            value=f"{result['straight_km']:.1f} km (road is ×{result['detour']:.1f})",
            inline=True,
        )
        embed.add_field(
            name="Route points", value=str(len(result["path"])), inline=True
        )
        notes = [
            f"{side['name']} start is {side['snap_m']:.0f} m from the nearest road"
            for side in (result["origin"], result["destination"])
            if side["snap_m"] > 500
        ]
        if notes:
            embed.set_footer(text="; ".join(notes))
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(DistanceCog(bot))
