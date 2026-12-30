# Using the workflows

You can run every workflow with **Execute workflow** (or **Open chat**) in the n8n editor. To give the forms and the chat a permanent address, turn the workflow on: **Publish** in n8n 2, **Active** in older versions.

## Workflow 1: transcript and summary

Start `transcribe_server.py` first (see [Next time](../README.md#next-time)). In the form, choose the language actually spoken (`vi`, `en`, `ja`, or `ja+en` for videos that switch between Japanese and English) and paste a YouTube link, or a file path on that machine such as `~/Movies/live.mp4` or `C:\Users\you\Videos\live.mp4` (without the quotation marks that *Copy as path* adds on Windows). n8n checks on the job every 15 seconds (for up to 6 hours). How long transcription takes depends on the chip and the Whisper model; `whisper-large-v3-turbo` is several times faster than `large-v3`. The transcript is summarized in 20-minute sections, then as a whole, and saved to `livestreams`.

- If you leave *Stream date* empty, it is taken from the actual start time on YouTube (or the file's date), converted to Vietnam time. Enter a date to override it (useful when a stream runs past midnight).
- Follow progress in the **Executions** tab.
- Ingesting the same video again **updates** the existing row instead of creating a duplicate.

For a YouTube link, only the audio is downloaded. Nothing is sent to a cloud transcription service. If the local service is not running or fails, the workflow stops and says why.

## Workflow 2: scene log

After ingesting the video with workflow 1, keep the service running and paste the same link or file path into the workflow 2 form. The service only picks the frames (at most one every 3 seconds, only those that changed) and keeps them; n8n sends them, 10 at a time, to the **Describe frames** agent, so the model and the wording are chosen in n8n.

- **Vision model** can be any chat model that accepts images (see [Bring your own key](../README.md#bring-your-own-key-byok)). Its timeout is set to 10 minutes for slow local models.
- Edit the prompt and the system message in the agent. Keep the JSON keys of the system message: the **Check reply** node reads them, tidies the scenes, and asks again (3 attempts, 20 seconds apart) when the reply is not valid JSON or the model fails.
- Each group of 10 frames is one step you can open under Executions. The frames are deleted from the service when the workflow finishes or gives up; n8n keeps its copy with the execution (roughly 0.5–1.5 MB per group at **High** detail, an estimate) until executions are pruned after 14 days.
- Only still frames are sent to the model: it sees no motion and hears no sound, so timestamps can be off by about 3 seconds and short shots can be missed.
- Running it again for a video replaces its scene log; links found by OCR are kept.

## Workflow 3: questions

Open workflow 3 and click **Open chat**. The agent answers in the language of the question. Examples:

- "What was yesterday's video about?" → lookup by date
- "Did the lipstick stream mention the price?" → lookup by **title**, then read the transcript
- "When does the red shirt appear?" / "What product is she holding?" / "How many people are there?" → search the scene log
- "What price is on the slide?" / "What is the discount code?" → search the OCR text (character-exact)
- "What does he say about Final Cut, and what is on screen at that moment?" → speech and picture of the same time range, side by side (`read_moment`)
- "Which links were opened in this video?" → list links, times and source (screen or speech)
- "Which videos are there recently?"

Answers always include timestamps. YouTube videos also get a link that jumps to the exact second; local files only get the timestamp and file name.

To embed the chat elsewhere: enable *Make Chat Publicly Available* on the chat node. For Telegram: replace the chat node with a **Telegram Trigger**, add a **Telegram → Send Message** node that sends `{{ $json.output }}`, and set the `sessionKey` of *Conversation memory* to the chat id.

## Command line with OCR

`ingest_video.py` is optional. It processes a local file without n8n and also reads on-screen text (OCR), with a Gemini key by default; see [extractor/README.md](../extractor/README.md). One command does all 4 steps (transcript, summary, OCR, scene log), in the `extractor` folder with `.venv` active:

```bash
python ingest_video.py ~/videos/live-10-11.mp4 --date 2026-11-10 --title "Live 10/11"
```

## Customization

- **Change model:** see [Bring your own key](../README.md#bring-your-own-key-byok). A small model (gpt-5-mini, Gemini Flash…) is enough for section summaries; the overall summary, the assistant and the frame descriptions may use a stronger one.
- **Section length:** change `CHUNK_MS` in the *Split into 20-minute sections* node (default 20 minutes).
- **Summary language:** `SUMMARY_LANGUAGE` in the *Prepare input* node of workflow 1 (default `English`; e.g. `Vietnamese`, `Japanese`).
- **Scene description language:** scene descriptions are in English too; edit the prompt of *Describe frames* in workflow 2 to change it. Scene logs made before 2026-12-18 are in Vietnamese, so the agent searches with keywords in both languages.
- **Prompts:** edit them directly in *Summarize each section*, *Overall summary*, *Describe frames* and the System Message of *Livestream assistant*.
- **Auto-ingest new livestreams:** add a workflow with a *Schedule Trigger* + YouTube Data API (`search?channelId=…&eventType=completed&type=video`) to find new streams and call workflow 1 (change its form trigger to an *Execute Workflow Trigger*, or call it through a Webhook).

## Cost and accuracy of the visual analysis

- Workflow 2 sends at most one frame every 3 seconds, and only frames that changed, so a video that changes little costs little. Measured with a strong cloud model on a fast-cut 720p video: about 25,000 tokens per minute of video at **High** detail.
- To read **links in the address bar** or small text on slides, choose **High** detail. **Low** is enough for questions about clothing, colours and objects, at about half the tokens.
- The cost is paid **once** at analysis time; Q&A afterwards only reads Postgres, so it is very cheap.
- AI-written timestamps may be a few seconds off; the YouTube link in the answer lets you check quickly.

## Do you need a vector database?

You only need one (pgvector) when the question **does not say which video**, such as "which video ever talked about product X?", or to search by an example image. Asking by date or by title is faster and more accurate with SQL as it is now, because the agent reads all the data of that video rather than a few retrieved fragments.

If you need it later, switch the Docker image to `pgvector/pgvector`, add a vector column to the existing tables and add one search tool. Nothing has to be rebuilt.
