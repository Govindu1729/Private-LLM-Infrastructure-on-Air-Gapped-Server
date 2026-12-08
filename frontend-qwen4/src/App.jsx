import { useState, useRef, useEffect } from 'react'

function App() {
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [streaming, setStreaming] = useState(false)
  const [streamContent, setStreamContent] = useState('')
  const messagesEndRef = useRef(null)

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }

  useEffect(() => {
    scrollToBottom()
  }, [messages, streamContent])

  const sendMessage = async () => {
    if (!input.trim() || streaming) return

    const userMessage = { role: 'user', content: input }
    const newMessages = [...messages, userMessage]
    setMessages(newMessages)
    setInput('')
    setStreaming(true)
    setStreamContent('')

    try {
      const response = await fetch('/v1/chat/completions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model: 'qwen4-35b-a3b',
          messages: newMessages,
          stream: true,
        }),
      })

      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      let fullContent = ''

      while (true) {
        const { done, value } = await reader.read()
        if (done) break

        const chunk = decoder.decode(value)
        const lines = chunk.split('\n').filter(line => line.startsWith('data: '))
        
        for (const line of lines) {
          const data = line.slice(6)
          if (data === '[DONE]') continue

          try {
            const parsed = JSON.parse(data)
            const content = parsed.choices[0]?.delta?.content || ''
            if (content) {
              fullContent += content
              setStreamContent(fullContent)
            }
          } catch (e) {
            console.error('Parse error:', e)
          }
        }
      }

      const assistantMessage = { role: 'assistant', content: fullContent }
      setMessages([...newMessages, assistantMessage])
      setStreamContent('')
    } catch (error) {
      console.error('Error:', error)
      setMessages([...newMessages, { role: 'assistant', content: 'Error: ' + error.message }])
    } finally {
      setStreaming(false)
    }
  }

  return (
    <div className="app">
      <div className="header">
        <h1>Qwen4-35B-A3B</h1>
        <p>Local LLM Agent · Single GPU · llama.cpp</p>
      </div>

      <div className="messages">
        {messages.map((msg, i) => (
          <div key={i} className={`message ${msg.role}`}>
            <div className="message-content">{msg.content}</div>
            {msg.tool_calls && msg.tool_calls.map((tc, j) => (
              <div key={j} className="tool-call">
                🔧 {tc.function.name}({JSON.stringify(tc.function.arguments)})
              </div>
            ))}
          </div>
        ))}
        
        {streaming && streamContent && (
          <div className="message assistant">
            <div className="message-content">{streamContent}</div>
          </div>
        )}
        
        {streaming && !streamContent && (
          <div className="message assistant streaming">
            Thinking...
          </div>
        )}
        
        <div ref={messagesEndRef} />
      </div>

      <div className="input-area">
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyPress={(e) => e.key === 'Enter' && sendMessage()}
          placeholder="Type your message..."
          disabled={streaming}
        />
        <button onClick={sendMessage} disabled={streaming || !input.trim()}>
          {streaming ? 'Streaming...' : 'Send'}
        </button>
      </div>
    </div>
  )
}

export default App
