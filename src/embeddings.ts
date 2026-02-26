import OpenAI from "openai";

export type EmbeddingModel = "text-embedding-3-small" | "text-embedding-3-large";

export const VECTOR_DIMS: Record<EmbeddingModel, number> = {
  "text-embedding-3-small": 1536,
  "text-embedding-3-large": 3072,
};

export class Embeddings {
  private client: OpenAI;
  private model: EmbeddingModel;

  constructor(apiKey: string, model: EmbeddingModel = "text-embedding-3-small") {
    this.client = new OpenAI({ apiKey });
    this.model = model;
  }

  async embed(text: string): Promise<number[]> {
    const response = await this.client.embeddings.create({
      model: this.model,
      input: text.slice(0, 8000), // safety trim
    });
    return response.data[0].embedding;
  }

  get dims(): number {
    return VECTOR_DIMS[this.model];
  }

  get modelName(): string {
    return this.model;
  }
}
