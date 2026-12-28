# Room tickets

For pages where several people meet, such as a game or a 3D space. The people meet in a relay that runs somewhere else; this add-on
only answers one question for it: is this signed-in person a host of this room?

- `POST /api/rooms/ticket`, optional body `{"room": "space/room"}` (needed only when there is more than one room)
- answer `{"ticket", "url", "invite"}`; 403 for everybody who is not a host; 404 while nothing is set up
- a ticket is good for two minutes and for one room; the relay accepts it once

It does nothing until `UPLOADS_DIR/.room-tickets/config.json` exists. The format stands at the top of `routes/room_tickets.py`. Use a
secret of its own for each account: whoever has it can open that account's rooms.
