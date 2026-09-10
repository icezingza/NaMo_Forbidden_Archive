# Memory Management System Architecture

This document describes the 5-Tier Hybrid Memory Architecture designed for real-time persona state management, contextual RAG, and reasoning lineage tracking.

## 1. Overview: Hybrid Memory Approach

The system combines **Vector DB** (semantic retrieval) and **Graph DB** (relationship & entity lineage tracking) to achieve dynamic context injection.

```
       +-------------------------------------------------------+
       |                  User Conversation                    |
       +-------------------------------------------------------+
                                   |
                +------------------+------------------+
                |                                     |
                v                                     v
   [Short-Term Memory]                   [Long-Term Memory]
  Sliding Window (10-15 turns)          Qdrant/FAISS + Neo4j
                |                                     |
                +------------------+------------------+
                                   |
                                   v
                         [RAG Execution Pipeline]
                      Embed -> Query -> Inject -> Generate
```

---

## 2. Memory Layers Breakdown

### A. Short-Term Memory (Session Context)
- **Mechanism:** Sliding Window buffer maintaining the last 10–15 conversational turns in active memory.
- **Purpose:** Immediate conversation state, local turn-by-turn coherence, and recent intent resolution.

### B. Long-Term Memory (Persistent Knowledge)
- **Vector DB (FAISS / Qdrant):** Dense semantic embeddings for micro-chunks (100–150 tokens) of lore, character background, and past interaction memories.
- **Graph DB (Neo4j):** Entity relationship graphs tracking character dynamics, lorebook connections, and long-term factual lineage.

---

## 3. RAG Pipeline Execution Flow

```
1. Embed    -> Convert user input and recent session context into vector embeddings.
2. Query    -> Execute hybrid search across FAISS/Qdrant (vector similarity) and Neo4j (graph lineage).
3. Inject   -> Format retrieved context items and inject into system prompt metadata block.
4. Generate -> Pass enriched prompt to LLM (Gemini / Grok) for response generation.
```

---

## 4. Emotional State Dynamics & Decay Formula

To ensure emotional state vectors evolve naturally without locking into extreme values or continuously decaying to zero, state updates follow an exponential moving decay model:

$$\text{new\_value} = \text{old\_value} \times 0.95 + \Delta$$

- `old_value`: Current emotional intensity vector.
- `0.95`: Retention multiplier per turn (5% decay back toward baseline).
- `\Delta`: Input intent multiplier derived from active conversation analysis.
