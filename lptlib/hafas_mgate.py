"""Client for the HAFAS mgate.exe (HCI) JSON API, as used by NAH.SH."""

from __future__ import annotations
from datetime import datetime, timedelta
from typing import Iterator, Optional, Union

from requests import post

from mdb import Address

from lptlib import clientwrapper
from lptlib.datastructures import GeoCoordinates, Stop, StopEvent
from lptlib.exceptions import NoGeoCoordinatesForAddress


__all__ = ["APIError", "Client", "ClientWrapper"]


# Default client identification as used by the NAH.SH web frontend.
DEFAULT_CLIENT = {"type": "IPH", "id": "NAHSH", "v": "3000700", "name": "NAHSHPROD"}


class APIError(Exception):
    """Indicates an error returned by the HAFAS mgate API."""

    def __init__(self, message: str, code: Optional[str] = None):
        super().__init__(message)
        self.code = code


class Client:
    """HAFAS mgate.exe (HCI) JSON client."""

    def __init__(
        self,
        url: str,
        access_id: str,
        *,
        client: Optional[dict] = None,
        version: str = "1.30",
        language: str = "deu",
    ):
        self.url = url
        self.access_id = access_id
        self.client = client or DEFAULT_CLIENT
        self.version = version
        self.language = language

    def _call(self, *requests: dict) -> list[dict]:
        """Sends the given service requests and returns their results."""
        body = {
            "id": "1",
            "ver": self.version,
            "lang": self.language,
            "auth": {"type": "AID", "aid": self.access_id},
            "client": self.client,
            "formatted": False,
            "svcReqL": list(requests),
        }
        response = post(self.url, json=body, timeout=10)
        response.raise_for_status()
        json = response.json()

        if (err := json.get("err", "OK")) != "OK":
            raise APIError(json.get("errTxt", err), err)

        results = json["svcResL"]

        for result in results:
            if (err := result.get("err", "OK")) != "OK":
                raise APIError(result.get("errTxt", err), err)

        return results

    def locations(self, query: str, *, max_results: int = 10) -> list[dict]:
        """Searches for locations matching the given query."""
        (result,) = self._call(
            {
                "meth": "LocMatch",
                "req": {
                    "input": {
                        "field": "S",
                        "loc": {"name": f"{query}?", "type": "ALL"},
                        "maxLoc": max_results,
                    }
                },
            }
        )
        return result["res"]["match"].get("locL", [])

    def nearby_stops(
        self,
        latitude: float,
        longitude: float,
        *,
        max_results: int = 10,
        radius: int = 2000,
    ) -> list[dict]:
        """Returns stops near the given coordinates."""
        (result,) = self._call(
            {
                "meth": "LocGeoPos",
                "req": {
                    "ring": {
                        "cCrd": {
                            "x": round(longitude * 1_000_000),
                            "y": round(latitude * 1_000_000),
                        },
                        "maxDist": radius,
                    },
                    "maxLoc": max_results,
                    "getPOIs": False,
                    "getStops": True,
                },
            }
        )
        return [
            loc for loc in result["res"].get("locL", []) if loc.get("type") == "S"
        ]

    def departure_board(self, location_id: str, *, max_results: int = 10) -> dict:
        """Returns the departure board for the given location."""
        (result,) = self._call(
            {
                "meth": "StationBoard",
                "req": {
                    "type": "DEP",
                    "stbLoc": {"lid": location_id},
                    "maxJny": max_results,
                },
            }
        )
        return result["res"]


def _parse_datetime(date: str, time: str) -> datetime:
    """Parses a HAFAS date (YYYYMMDD) and time (H...HMMSS) into a datetime."""
    hours, minutes, seconds = int(time[:-4]), int(time[-4:-2]), int(time[-2:])
    return datetime.strptime(date, "%Y%m%d") + timedelta(
        hours=hours, minutes=minutes, seconds=seconds
    )


def _make_stop_event(journey: dict, common: dict) -> StopEvent:
    """Creates a stop event from the respective StationBoard journey."""
    product = common["prodL"][journey["prodX"]]
    product_context = product.get("prodCtx", {})
    stop = journey["stbStop"]
    estimated = None

    if (rt_time := stop.get("dTimeR")) is not None:
        estimated = _parse_datetime(stop.get("dDateR", journey["date"]), rt_time)

    return StopEvent(
        product_context.get("catOutL", product["name"]),
        product_context.get("line", product["name"]),
        journey["dirTxt"],
        _parse_datetime(journey["date"], stop["dTimeS"]),
        estimated,
    )


def _make_stop(location: dict, departures: list[StopEvent]) -> Stop:
    """Creates a stop from the respective location."""
    coordinates = location["crd"]

    return Stop(
        str(location["lid"]),
        str(location["name"]),
        GeoCoordinates(coordinates["y"] / 1_000_000, coordinates["x"] / 1_000_000),
        departures,
    )


class ClientWrapper(clientwrapper.ClientWrapper):
    """Wraps a HAFAS mgate client."""

    def get_departures_geo(
        self,
        geo: GeoCoordinates,
        *,
        stops: Optional[int] = None,
        departures: Optional[int] = None,
    ) -> Iterator[Stop]:
        """Yields stops for the given geo coordinates."""
        for location in self.client.nearby_stops(
            geo.latitude, geo.longitude, max_results=stops or 10
        ):
            board = self.client.departure_board(
                location["lid"], max_results=departures or 10
            )

            if not (journeys := board.get("jnyL")):
                continue

            yield _make_stop(
                location,
                [_make_stop_event(journey, board["common"]) for journey in journeys],
            )

    def address_to_geo(self, address: Union[Address, str]) -> GeoCoordinates:
        """Converts an address into geo coordinates."""
        for location in self.client.locations((address := str(address))):
            if location.get("type") == "A":
                coordinates = location["crd"]
                return GeoCoordinates(
                    coordinates["y"] / 1_000_000, coordinates["x"] / 1_000_000
                )

        raise NoGeoCoordinatesForAddress(address)

    def get_departures_addr(
        self,
        address: Union[Address, str],
        *,
        stops: Optional[int] = None,
        departures: Optional[int] = None,
    ) -> Iterator[Stop]:
        """Yields departures for the given address."""
        yield from self.get_departures_geo(
            self.address_to_geo(address), stops=stops, departures=departures
        )
