# Devices and automations

[← Back](../README.md)

## Control devices

Turn on **Control Home Assistant** in the options, then choose the devices under **Settings → Voice assistants → Expose**. Expose only what you want to control by voice.

## Ask Mistral in an automation

```yaml
- action: conversation.process
  data:
    agent_id: conversation.mistral_ai_conversation
    text: >
      The doorbell rang at {{ now().strftime('%H:%M') }}.
      Write a short, friendly notification.
  response_variable: result
- action: notify.mobile_app
  data:
    message: "{{ result.response.speech.plain.speech }}"
```

For structured answers or pictures, use the `ai_task.generate_data` action with the Mistral AI Task entity.

## Follow-up questions

When a reply ends with a question mark, Home Assistant keeps listening without the wake word. Your satellite has to support that.
