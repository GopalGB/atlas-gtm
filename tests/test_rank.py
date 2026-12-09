from atlas_gtm.rank import numbers_in, rank_passages, split_sentences, tokenize


def test_tokenize_stems_and_drops_stopwords():
    assert tokenize("The companies are growing quickly") == ["company", "grow", "quick"]


def test_split_sentences():
    text = "First sentence is long enough to keep here. The second one is also long enough to be kept!\nshort"
    assert len(split_sentences(text)) == 2


def test_numbers():
    assert numbers_in("valued at $52.8 billion, growing 18.7% a year") >= {"$52.8billion", "18.7%"}


def test_rank_passages_prefers_relevant_numeric_sentence():
    passages = [
        "Subscribe to our newsletter to get the full fraud market report today.",
        "The global fraud detection market was valued at $52.8 billion in 2025 by analysts.",
        "Our office dog is named Biscuit and loves long walks in the park every day.",
    ]
    ranked = rank_passages("How large is the global fraud detection market?", passages, k=3)
    assert ranked and ranked[0][1] == 1
    assert all(i != 0 for _, i in ranked)  # boilerplate filtered
