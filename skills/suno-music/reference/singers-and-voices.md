# Singers and voices

`suno` is defined in [SKILL.md](../SKILL.md).

## Which one do I need?

| The ask | Use | Keeps | Lasts |
|---|---|---|---|
| "a raspy male country singer" | describe it in `style` (+ `vocal_gender`) | nothing; new voice each time | n/a |
| "the same vibe as that last song" | **style persona** | the style and character, **NOT the voice** | no expiry documented |
| "sing it in MY voice" | **real person's voice** (`voiceId`) | that person's voice | days only |
| "sound like <a famous singer>" | a described style, no name | n/a | n/a |

## Singer by description

```bash
suno '{"action":"generate","title":"Night Shift","style":"slow blues, gravelly low male baritone, close and dry vocal, brushed drums","vocal_gender":"m","lyrics":"[Verse]\n..."}'
```

## Style persona

Made from a finished song that has Suno ids. It answers at once with `data.personaId`.

```bash
suno '{"action":"generate_persona","filename":"acme-anthem.mp3","name":"Acme house band","description":"warm country pop, twangy guitar, relaxed male lead"}'
suno '{"action":"generate","persona_id":"<personaId>","persona_model":"style_persona","lyrics":"[Verse]\n...","title":"Next one"}'
```

- `name` and `description` are required; `style`, `vocal_start`, `vocal_end` are optional (10-30 s piece, default 0-30).
- One persona per song clip. Make it within 14 days of the song.
- Keep the id in your notes with the song it came from.
- Give lyrics when you use it. `generate`, `upload_extend` and `mashup` take `persona_id`; `extend` and `cover` do not.

## A real person's own voice

Rules: the **living person** who agreed records Suno's check phrase **freshly**. Never a clone, voice conversion,
text-to-speech or old audio. No phrase from them = no voice. Do not offer a workaround.

**Say to the person:** "I can make a singing voice from your recordings. They go to an outside music service. You
record two things: a short clip of you singing, then a sentence the system gives you, sung or spoken by you right
now. The voice only lasts a few days; next time you record a new sentence. Do you agree? Please reply yes."
Save their reply and the date before step 1.

1. **Host the sample** (clean, little background noise). `file_upload` takes a public URL or a file on the server:
   ```bash
   suno '{"action":"file_upload","fileUrl":"https://.../sample.mp3"}'        # answer: data.downloadUrl
   suno '{"action":"file_upload","file":"uploads/sample.wav"}'
   ```
   `file` must be `uploads/<name>` or `generated_music/<name>`, audio only, 50 MB max; `uploadPath` and `fileName`
   are optional. The host deletes files after 3 days.
2. **Ask for the phrase.** The seconds are whole numbers marking the clean singing part; `language` is optional
   (`en zh es fr pt de ja ko hi ru`).
   ```bash
   suno '{"action":"voice_validate","voiceUrl":"<downloadUrl>","vocalStartS":0,"vocalEndS":15,"language":"en"}'   # data.taskId  (A)
   ```
3. **Read the phrase.** Ask again after a few seconds until `data.status` is `wait_validating`; show the person
   `data.validateInfo`. `processing_validate_fail` or `fail`: pick a cleaner part and redo step 2.
   ```bash
   suno '{"action":"voice_validate_info","task_id":"<A>"}'
   ```
4. **The person records that phrase now** (singing works best). Host it with `file_upload` as in step 1.
5. **Make the voice.**
   ```bash
   suno '{"action":"voice_generate","task_id":"<A>","verifyUrl":"<downloadUrl of the phrase>","voiceName":"My voice","singerSkillLevel":"beginner"}'   # data.taskId  (B)
   suno '{"action":"voice_info","task_id":"<B>"}'       # data.voiceId when status is success
   ```
   `singerSkillLevel`: `beginner` (default), `intermediate`, `advanced`, `professional`. `description` and `style`
   are optional.
6. **Check it, then sing.** Always `voice_check` before a paid song.
   ```bash
   suno '{"action":"voice_check","task_id":"<B>"}'      # data.isAvailable
   suno '{"action":"generate","persona_id":"<voiceId>","persona_model":"voice_persona","vocal_gender":"f",
     "title":"My song","style":"acoustic pop","lyrics":"[Verse]\n..."}'
   ```
   Set `vocal_gender` to the person's (the default is `m`). Give lyrics.

**Phrase expired?** Ask for a new one for the same task A, then read it (needs `DOMAIN` or `SUNO_CALLBACK_URL`):

```bash
suno '{"action":"voice_regenerate","task_id":"<A>"}'
suno '{"action":"voice_validate_info","task_id":"<A>"}'
```

The same person records the new phrase, freshly (step 4).

**Expiry.** Plan on about **2 days** (observed; there is no keep-alive). A dead voice fails with "expired" or code
553. Start over: the person records a new phrase. A style persona made from a song in that voice keeps the style
only, not the voice.

## The tag with a stored voice

`[SUNO_GENERATE:line one / line two|voice|title:...|style:...]` reads `voice_persona_id` from the active profile
file (`/app/runtime/profiles/<id>.json`, a Docker path fixed in the code; the profile API does not manage this key).
Plain lines only, no `[Verse]`. With no id there, `voice` silently gives a default voice. The reliable way is the
direct call with `persona_id`. Never invent an id or use another person's.
