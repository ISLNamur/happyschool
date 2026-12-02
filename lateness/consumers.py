# This file is part of HappySchool.
#
# HappySchool is the legal property of its developers, whose names
# can be found in the AUTHORS file distributed with this source
# distribution.
#
# HappySchool is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# HappySchool is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with HappySchool.  If not, see <http://www.gnu.org/licenses/>.

import json

from asgiref.sync import async_to_sync
from channels.generic.websocket import WebsocketConsumer


class UpdateLatenessEntries(WebsocketConsumer):
    def connect(self) -> None:
        """Establish a new websocket connection and join lateness group."""
        self.lateness_group = "lateness"

        async_to_sync(self.channel_layer.group_add)(self.lateness_group, self.channel_name)
        self.accept()

    def disconnect(self, close_code) -> None:
        """Leave channel group when disconnecting."""
        async_to_sync(self.channel_layer.group_discard)(self.lateness_group, self.channel_name)

    def receive(self, text_data: str):
        """Route last lateness datetime to all members of the group."""
        data = json.loads(text_data)

        last_lateness = data["datetime"]

        async_to_sync(self.channel_layer.group_send)(
            self.lateness_group, {"type": "lateness.update", "last_lateness": last_lateness}
        )

    def lateness_update(self, event: dict) -> None:
        """Send last lateness datetime."""
        self.send(text_data=json.dumps({"last_lateness": event["last_lateness"]}))
